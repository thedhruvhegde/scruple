"""The remote grader for lab tasks: an HTTP service a lab's training harness calls.

Two bearer tokens, compared in constant time:

- **operator** (`SCRUMPLE_LABS_OPERATOR_TOKEN`): batch-grades uploaded trajectories
  (`POST /v1/grade`, at most `MAX_BATCH` per request) and reads full grades. A server
  started without one refuses both (403).
- **agent** (`SCRUMPLE_LABS_AGENT_TOKEN`, optional): when set, every task and episode
  endpoint needs it (or the operator token); 401 otherwise. Without it they are open
  (for a harness on localhost).

Live episodes (`POST /v1/episodes`, `.../call`, `.../grade`) are played on a fresh salt
each, so a live case is a new case of the task's family, seed and knobs, never the
exported case or another live episode's (an agent cannot read one episode's grade and
replay it on another). An episode is graded once; asking for the grade closes it.
The agent sees a redacted grade (reward, gate, pass/fail per check id); explanations
name the hidden truth and are for operators.

Everything is synthetic.
"""

from __future__ import annotations

import hmac
import os
import secrets
import time
from collections import OrderedDict
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from scruple.agents.errors import EpisodeError
from scruple.agents.keys import new_salt
from scruple.api.strict import install_validation_handler
from scruple.finops.tasks import Grade, GradingError, Trajectory, case_salt
from scruple.labs.core import LabEpisode
from scruple.labs.export import LABS_VERSION, LabTaskSpec, error_grade, grade_episode, grade_safe
from scruple.labs.registry import all_families, get_family
from scruple.version import package_version

MAX_BATCH = 512
MAX_CALLS_PER_TRAJECTORY = 5_000
OPERATOR_TOKEN_ENV = "SCRUMPLE_LABS_OPERATOR_TOKEN"  # noqa: S105 - variable name
AGENT_TOKEN_ENV = "SCRUMPLE_LABS_AGENT_TOKEN"  # noqa: S105 - variable name


class GradeRequest(BaseModel):
    trajectories: list[Trajectory] = Field(max_length=MAX_BATCH)


class StartRequest(BaseModel):
    task_id: str = Field(max_length=128)


class CallRequest(BaseModel):
    tool: str = Field(max_length=200)
    args: dict[str, Any] | None = None


class _Live:
    def __init__(self, spec: LabTaskSpec, salt: str | None) -> None:
        if spec.keyed and salt is None:
            raise HTTPException(409, f"{spec.task_id} is keyed; start the server with its salt")
        base = case_salt(salt) if spec.keyed and salt is not None else "unkeyed"
        self.spec = spec
        self.episode: LabEpisode = get_family(spec.family).new_episode(
            spec.seed, spec.case_type, salt=f"{base}|live|{new_salt()}"
        )
        self.grade: Grade | None = None


def agent_grade(g: Grade) -> dict[str, Any]:
    return {
        "task_id": g.task_id,
        "reward": g.reward,
        "gate": g.gate,
        "submitted": g.submitted,
        "checks": [{"id": c.id, "passed": c.passed} for c in g.checks],
        "error": g.error,
    }


def _bearer(authorization: str | None, token: str | None) -> bool:
    if token is None or not authorization:
        return False
    scheme, _, tok = authorization.partition(" ")
    return scheme.lower() == "bearer" and hmac.compare_digest(tok.strip().encode(), token.encode())


def token_from_env(name: str) -> str | None:
    tok = os.environ.get(name, "").strip()
    return tok or None


def build_app(
    tasks: dict[str, LabTaskSpec],
    *,
    salt: str | None = None,
    operator_token: str | None = None,
    agent_token: str | None = None,
    max_episodes: int = 10_000,
) -> FastAPI:
    app = FastAPI(title="scrumple labs grader", version=package_version())
    install_validation_handler(app)
    live: OrderedDict[str, _Live] = OrderedDict()

    def operator(auth: str | None) -> bool:
        return _bearer(auth, operator_token)

    def need_agent(auth: str | None) -> None:
        if agent_token is None or operator(auth) or _bearer(auth, agent_token):
            return
        raise HTTPException(401, "send Authorization: Bearer <agent token>")

    def spec_of(tid: str) -> LabTaskSpec:
        s = tasks.get(tid)
        if s is None:
            raise HTTPException(404, f"unknown task {tid!r}")
        return s

    def episode_of(eid: str) -> _Live:
        x = live.get(eid)
        if x is None:
            raise HTTPException(404, f"unknown episode {eid!r}")
        return x

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "tasks": len(tasks), "labs_version": LABS_VERSION, "synthetic": True}

    @app.get("/v1/families")
    def families() -> dict[str, Any]:
        return {
            "families": [
                {
                    "family": f.name,
                    "title": f.title,
                    "verifier": {
                        "id": f.verifier.id,
                        "version": f.verifier.version,
                        "fingerprint": f.verifier.fingerprint,
                    },
                    "tools": [t.name for t in f.tools],
                    "kinds": sorted(f.kinds),
                }
                for f in all_families()
            ]
        }

    @app.get("/v1/tasks")
    def list_tasks(
        family: str | None = None,
        limit: int = 100,
        offset: int = 0,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        need_agent(authorization)
        ids = [t for t, s in tasks.items() if family is None or s.family == family]
        lim = max(0, min(limit, 1000))
        return {"total": len(ids), "task_ids": ids[max(0, offset) : max(0, offset) + lim]}

    @app.get("/v1/tasks/{task_id}")
    def get_task(task_id: str, authorization: str | None = Header(default=None)) -> dict[str, Any]:
        need_agent(authorization)
        return spec_of(task_id).model_dump(mode="json")

    @app.post("/v1/grade")
    def grade(
        req: GradeRequest, authorization: str | None = Header(default=None)
    ) -> dict[str, Any]:
        if operator_token is None:
            raise HTTPException(
                403,
                "batch grading is disabled: start the server with an operator token "
                f"({OPERATOR_TOKEN_ENV})",
            )
        if not operator(authorization):
            raise HTTPException(401, "batch grading needs Authorization: Bearer <operator token>")
        t0 = time.perf_counter()
        out = []
        for t in req.trajectories:
            if len(t.calls) > MAX_CALLS_PER_TRAJECTORY:
                spec = tasks.get(t.task_id)
                out.append(error_grade(t.task_id, spec.env if spec else "", "too many calls"))
                continue
            out.append(grade_safe(tasks.get(t.task_id), t, salt=salt))
        return {
            "grades": [g.model_dump(mode="json") for g in out],
            "n": len(out),
            "seconds": round(time.perf_counter() - t0, 4),
        }

    @app.post("/v1/episodes")
    def start(
        req: StartRequest, authorization: str | None = Header(default=None)
    ) -> dict[str, Any]:
        need_agent(authorization)
        spec = spec_of(req.task_id)
        eid = "lv-" + secrets.token_hex(8)
        live[eid] = _Live(spec, salt)
        while len(live) > max_episodes:
            live.popitem(last=False)
        return {
            "episode_id": eid,
            "task_id": spec.task_id,
            "observation": live[eid].episode.observe().model_dump(mode="json"),
        }

    @app.post("/v1/episodes/{episode_id}/call")
    def call(
        episode_id: str, req: CallRequest, authorization: str | None = Header(default=None)
    ) -> dict[str, Any]:
        need_agent(authorization)
        x = episode_of(episode_id)
        if x.grade is not None:
            raise HTTPException(409, "the episode is closed")
        try:
            result = x.episode.call(req.tool, req.args)
        except EpisodeError as exc:
            raise HTTPException(400, str(exc)) from None
        if req.tool == "submit_decision":
            return {"submitted": True}
        return {"result": result}

    @app.get("/v1/episodes/{episode_id}/grade")
    def episode_grade(
        episode_id: str, authorization: str | None = Header(default=None)
    ) -> dict[str, Any]:
        need_agent(authorization)
        x = episode_of(episode_id)
        if x.grade is None:
            try:
                x.grade = grade_episode(x.spec, x.episode)
            except GradingError as exc:
                raise HTTPException(409, str(exc)) from None
        return x.grade.model_dump(mode="json") if operator(authorization) else agent_grade(x.grade)

    return app


def serve(
    tasks: dict[str, LabTaskSpec],
    host: str = "127.0.0.1",
    port: int = 8078,
    *,
    salt: str | None = None,
    operator_token: str | None = None,
    agent_token: str | None = None,
) -> None:  # pragma: no cover
    import uvicorn

    app = build_app(
        tasks,
        salt=salt,
        operator_token=operator_token or token_from_env(OPERATOR_TOKEN_ENV),
        agent_token=agent_token or token_from_env(AGENT_TOKEN_ENV),
    )
    uvicorn.run(app, host=host, port=port)


__all__ = [
    "AGENT_TOKEN_ENV",
    "MAX_BATCH",
    "OPERATOR_TOKEN_ENV",
    "agent_grade",
    "build_app",
    "serve",
    "token_from_env",
]
