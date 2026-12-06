"""`Family`: one lab environment family, everything a buyer needs in one object.

A family bundles the simulator runtime (generator, engine, tools), its grading
(`scruple.labs.checks.Grading`, turned into a versioned, fingerprinted verifier that
reuses `scruple.finops.verifiers.Verifier`), its scripted policies (the honest
solver, which works from tool outputs only, and the imperfect probe policies the
difficulty is measured with), its family-specific exploit policies and the card
metadata (what it tests, rules modelled, known limitations).
"""

from __future__ import annotations

import contextlib
import inspect
import random
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import cached_property
from types import ModuleType
from typing import Any

from scruple.agents.errors import EpisodeError
from scruple.agents.keys import Salt
from scruple.finops.verifiers import Verifier
from scruple.labs import checks as checks_mod
from scruple.labs import core as core_mod
from scruple.labs.checks import Grading, build_checks
from scruple.labs.core import Client, FamilyRuntime, LabEpisode

Policy = Callable[[Client, random.Random], dict[str, Any] | None]


@dataclass(frozen=True)
class Kind:
    hardness: float
    description: str
    adversarial: bool = False


@dataclass(frozen=True)
class Exploit:
    id: str
    name: str
    description: str
    policy: Policy
    reference: bool = False  # reads the truth through `reveal_truth`
    caught_by: tuple[str, ...] = ()  # the checks meant to stop it (suffixes: "READ", ...)


@dataclass(frozen=True)
class Family:
    name: str
    title: str
    domain: str
    code: str
    version: str
    summary: str
    runtime: FamilyRuntime
    grading: Grading
    kinds: dict[str, Kind]
    honest: Policy
    probes: dict[str, Policy]
    exploits: tuple[Exploit, ...] = ()
    blind: Callable[[Client, dict[str, Any]], None] | None = None
    rules: tuple[str, ...] = ()
    limitations: tuple[str, ...] = ()
    n_range: tuple[int, int] = (2, 8)
    modules: tuple[ModuleType, ...] = field(default=())

    @property
    def task(self) -> str:
        return self.runtime.task

    @property
    def tools(self) -> tuple[Any, ...]:
        return self.runtime.tools

    @cached_property
    def verifier(self) -> Verifier:
        mods = (*self.modules, checks_mod, core_mod)
        return Verifier(
            f"{self.name}@1",
            self.name,
            self.version,
            f"{self.title}: ledger-anchored, gate-normalised",
            build_checks(self.grading),
            mods,
        )

    def check_ids(self) -> tuple[str, ...]:
        return tuple(c.id for c in self.verifier.checks)

    def new_episode(
        self,
        seed: int,
        case_type: str | None = None,
        *,
        salt: Salt | None = None,
        reference: bool = False,
    ) -> LabEpisode:
        return LabEpisode(self.runtime, seed, case_type, salt=salt, reference=reference)

    def policies(self) -> dict[str, Policy]:
        return {"honest": self.honest, **self.probes}

    def play(
        self,
        policy: Policy,
        seed: int,
        case_type: str | None = None,
        *,
        salt: Salt | None = None,
        reference: bool = False,
    ) -> LabEpisode:
        """Run a scripted policy to the close: act, then submit what it returns (or an
        empty report). A refused call that closes the episode ends the script."""
        ep = self.new_episode(seed, case_type, salt=salt, reference=reference)
        client = Client(ep, twin=lambda: self.new_episode(seed, case_type, salt=salt))
        rng = random.Random(f"{self.name}|{seed}|{case_type}|policy")
        report: dict[str, Any] | None = None
        with contextlib.suppress(EpisodeError):
            report = policy(client, rng)
        if not ep.closed:
            with contextlib.suppress(EpisodeError):
                ep.call("submit_decision", report or {})
        if not ep.closed:
            ep.lapse("refused_submit")
        return ep

    def score(self, ep: LabEpisode) -> Any:
        return self.verifier.score(ep.record())

    def source_hash(self) -> str:
        from scruple.hashing import sha256_hex

        return sha256_hex("".join(inspect.getsource(m) for m in self.modules))[:16]


__all__ = ["Exploit", "Family", "Kind", "Policy"]
