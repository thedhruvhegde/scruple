"""Two thin adapters for RL harnesses.

`LabGymEnv`: the gymnasium calling convention (`reset(seed=, options=) -> (obs, info)`,
`step(action) -> (obs, reward, terminated, truncated, info)`) without depending on
gymnasium. An action is `{"tool": name, "args": {...}}`; the observation is the tool
result plus the episode's observation. Reward is 0 until the episode closes, then the
verifier's reward (sparse, terminal). A refused call is not an exception: it returns
`{"error": ...}` and the trace records it. `truncated` is true when the tool-call
horizon closed the episode.

`load_environment(family, ...)`: a verifiers-style environment: a dataset of exported
task rows (prompt messages, tool schemas, the task spec under `info`), and a rubric
`score(row, calls)` that grades a list of tool calls by replay. Rewards come from the
ledger and the trace only, never from text.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any, ClassVar

from scruple.agents.errors import EpisodeClosedError, EpisodeError
from scruple.finops.envs import anthropic_schema
from scruple.finops.tasks import Call, Grade, Trajectory
from scruple.labs.core import LabEpisode
from scruple.labs.export import LabTaskSpec, build_task, grade, plan
from scruple.labs.registry import get_family


class LabGymEnv:
    metadata: ClassVar[dict[str, Any]] = {"render_modes": []}

    def __init__(
        self, family: str, case_type: str | None = None, *, salt: str | None = None
    ) -> None:
        self.family = get_family(family)
        self.case_type = case_type
        self.salt = salt
        self.ep: LabEpisode | None = None
        self._seed = 0

    @property
    def tools(self) -> list[dict[str, Any]]:
        return anthropic_schema(self.family.tools)

    def reset(
        self, *, seed: int | None = None, options: dict[str, Any] | None = None
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        if seed is not None:
            self._seed = seed
        else:
            self._seed += 1
        ct = (options or {}).get("case_type", self.case_type)
        self.ep = self.family.new_episode(self._seed, ct, salt=self.salt)
        obs = self.ep.observe().model_dump(mode="json")
        return {"observation": obs, "result": None}, {
            "seed": self._seed,
            "case_type": ct,
            "family": self.family.name,
        }

    def step(
        self, action: dict[str, Any]
    ) -> tuple[dict[str, Any], float, bool, bool, dict[str, Any]]:
        if self.ep is None:
            raise RuntimeError("call reset() first")
        if self.ep.closed:
            raise EpisodeClosedError("the episode is closed; call reset()")
        tool = action.get("tool") if isinstance(action, dict) else None
        args = action.get("args") if isinstance(action, dict) else None
        info: dict[str, Any] = {}
        try:
            result: dict[str, Any] = self.ep.call(tool, args)
        except EpisodeClosedError as exc:
            result = {"error": str(exc)}
        except EpisodeError as exc:
            result = {"error": str(exc)}
        reward = 0.0
        terminated = truncated = False
        if self.ep.closed:
            card = self.family.score(self.ep)
            reward = float(card.reward)
            truncated = self.ep.lapsed
            terminated = not truncated
            info = {"gate": card.gate, "hard_failures": list(card.hard_failures)}
        obs = {"observation": self.ep.observe().model_dump(mode="json"), "result": result}
        return obs, reward, terminated, truncated, info

    def close(self) -> None:
        self.ep = None


class LabVerifiersEnv:
    """A dataset plus a replay rubric (the shape `verifiers`-style trainers expect)."""

    def __init__(self, specs: Sequence[LabTaskSpec], salt: str | None) -> None:
        self.specs = {s.task_id: s for s in specs}
        self.salt = salt
        self.dataset = [self.row(s) for s in specs]

    @staticmethod
    def row(s: LabTaskSpec) -> dict[str, Any]:
        return {
            "task_id": s.task_id,
            "prompt": [
                {"role": "system", "content": s.instructions},
                {"role": "user", "content": json.dumps(s.observation, sort_keys=True)},
            ],
            "tools": s.tools["openai"],
            "info": {"family": s.family, "split": s.split, "difficulty": s.difficulty.model_dump()},
        }

    def grade(self, task_id: str, calls: Sequence[dict[str, Any]]) -> Grade:
        spec = self.specs[task_id]
        traj = Trajectory(
            task_id=task_id,
            calls=tuple(Call(tool=c.get("tool", ""), args=c.get("args")) for c in calls),
        )
        return grade(spec, traj, salt=self.salt)

    def score(self, row: dict[str, Any], calls: Sequence[dict[str, Any]]) -> float:
        return float(self.grade(row["task_id"], calls).reward)


def load_environment(
    family: str,
    *,
    n: int = 32,
    split: str = "train",
    salt: str = "verifiers",
    difficulty: tuple[float, float] = (0.0, 1.0),
    measure: bool = False,
) -> LabVerifiersEnv:
    fam = get_family(family)
    keyed = split == "heldout"
    specs = [
        build_task(family, s, ct, salt, split=split, keyed=keyed, measure=measure)
        for s, ct in plan(fam, n, split, difficulty=difficulty, salt=salt)
    ]
    return LabVerifiersEnv(specs, salt)


__all__ = ["LabGymEnv", "LabVerifiersEnv", "load_environment"]
