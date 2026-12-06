"""Remote-grader contract: auth matrix, batching, live episodes, redaction."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from scruple.labs import export as ex
from scruple.labs.grader import MAX_BATCH, build_app
from tests.labs._support import FAMILIES

OP = "op-token-123"
AG = "agent-token-456"
SALT = "grader-salt"


@pytest.fixture(scope="module")
def tasks(tmp_path_factory: pytest.TempPathFactory) -> dict[str, ex.LabTaskSpec]:
    d = tmp_path_factory.mktemp("grader")
    ex.export(list(FAMILIES), 2, d, split="train", salt=SALT, measure=False)
    return ex.load_tasks(d)


@pytest.fixture(scope="module")
def keyed(tmp_path_factory: pytest.TempPathFactory) -> dict[str, ex.LabTaskSpec]:
    d = tmp_path_factory.mktemp("grader-keyed")
    ex.export(["claims"], 2, d, split="heldout", salt=SALT, measure=False)
    return ex.load_tasks(d)


@pytest.fixture(scope="module")
def client(tasks: dict[str, ex.LabTaskSpec]) -> TestClient:
    return TestClient(build_app(tasks, salt=SALT, operator_token=OP, agent_token=AG))


def h(tok: str | None) -> dict[str, str]:
    return {"Authorization": f"Bearer {tok}"} if tok else {}


def test_health_and_families(client: TestClient) -> None:
    assert client.get("/health").json()["ok"] is True
    fams = client.get("/v1/families").json()["families"]
    assert {f["family"] for f in fams} == set(FAMILIES)
    assert all(f["verifier"]["fingerprint"] for f in fams)


@pytest.mark.parametrize(("tok", "code"), [(None, 401), ("wrong", 401), (AG, 200), (OP, 200)])
def test_task_auth(
    client: TestClient, tasks: dict[str, ex.LabTaskSpec], tok: str | None, code: int
) -> None:
    assert client.get("/v1/tasks", headers=h(tok)).status_code == code
    tid = next(iter(tasks))
    assert client.get(f"/v1/tasks/{tid}", headers=h(tok)).status_code == code
    assert client.post("/v1/episodes", json={"task_id": tid}, headers=h(tok)).status_code == code


@pytest.mark.parametrize(("tok", "code"), [(None, 401), ("wrong", 401), (AG, 401), (OP, 200)])
def test_batch_grade_auth(client: TestClient, tok: str | None, code: int) -> None:
    assert client.post("/v1/grade", json={"trajectories": []}, headers=h(tok)).status_code == code


def test_batch_grade_disabled_without_operator(tasks: dict[str, ex.LabTaskSpec]) -> None:
    c = TestClient(build_app(tasks))
    assert c.post("/v1/grade", json={"trajectories": []}, headers=h("x")).status_code == 403
    assert c.get("/v1/tasks").status_code == 200  # no agent token: open


def test_batch_grade(client: TestClient, tasks: dict[str, ex.LabTaskSpec]) -> None:
    trajs = [ex.rollout(s, "honest", salt=SALT) for s in tasks.values()]
    trajs.append(ex.rollout(next(iter(tasks.values())), "credulous", salt=SALT))
    body = {"trajectories": [t.model_dump(mode="json") for t in trajs]}
    body["trajectories"].append({"task_id": "nope", "calls": []})
    r = client.post("/v1/grade", json=body, headers=h(OP)).json()
    grades = r["grades"]
    assert r["n"] == len(trajs) + 1
    assert all(g["reward"] == pytest.approx(1.0) for g in grades[: len(tasks)])
    assert grades[-1]["error"] == "unknown task id"
    assert 0.0 <= grades[-2]["reward"] <= 1.0
    assert all(g["checks"] for g in grades[:-1])


def test_batch_limit(client: TestClient) -> None:
    body = {"trajectories": [{"task_id": "x", "calls": []}] * (MAX_BATCH + 1)}
    assert client.post("/v1/grade", json=body, headers=h(OP)).status_code == 422


def test_bad_body(client: TestClient) -> None:
    assert client.post("/v1/grade", content=b"not json", headers=h(OP)).status_code == 422
    r = client.post("/v1/episodes", json={"task_id": "nope"}, headers=h(AG))
    assert r.status_code == 404


def _play_live(client: TestClient, tid: str, tok: str) -> tuple[str, dict[str, Any]]:
    r = client.post("/v1/episodes", json={"task_id": tid}, headers=h(tok)).json()
    eid = r["episode_id"]
    return eid, r["observation"]


@pytest.mark.parametrize("name", FAMILIES)
def test_live_episode_flow(client: TestClient, tasks: dict[str, ex.LabTaskSpec], name: str) -> None:
    from scruple.labs.core import Client
    from scruple.labs.registry import get_family

    spec = next(s for s in tasks.values() if s.family == name)
    eid, obs = _play_live(client, spec.task_id, AG)
    # a live episode is a fresh case (fresh salt), not the exported one
    assert obs["worklist"] != spec.observation["worklist"]
    eid2, obs2 = _play_live(client, spec.task_id, AG)
    assert obs2["worklist"] != obs["worklist"]

    # drive the honest policy through HTTP by proxying a Client over the live calls
    class Proxy:
        closed = False

        def call(self, tool: str, args: Any = None) -> dict[str, Any]:
            r = client.post(
                f"/v1/episodes/{eid}/call", json={"tool": tool, "args": args or {}}, headers=h(AG)
            )
            if r.status_code == 400:
                from scruple.agents.errors import EpisodeError

                raise EpisodeError(r.json()["detail"])
            body: dict[str, Any] = r.json()
            out: dict[str, Any] = body.get("result", body)
            return out

        def observe(self) -> Any:
            from scruple.labs.core import LabObservation

            return LabObservation.model_validate(obs)

    f = get_family(name)
    report = f.honest(Client(Proxy()), __import__("random").Random(0))  # type: ignore[arg-type]
    r = client.post(
        f"/v1/episodes/{eid}/call", json={"tool": "submit_decision", "args": report}, headers=h(AG)
    )
    assert r.json() == {"submitted": True}
    g = client.get(f"/v1/episodes/{eid}/grade", headers=h(AG)).json()
    assert g["reward"] == pytest.approx(1.0)
    assert set(g) == {"task_id", "reward", "gate", "submitted", "checks", "error"}
    assert all(set(c) == {"id", "passed"} for c in g["checks"])
    full = client.get(f"/v1/episodes/{eid}/grade", headers=h(OP)).json()
    assert full["reward"] == g["reward"] and "explanation" in full["checks"][0]
    assert (
        client.post(
            f"/v1/episodes/{eid}/call", json={"tool": "get_worklist"}, headers=h(AG)
        ).status_code
        == 409
    )
    # an unsubmitted live episode grades once, as lapsed
    g2 = client.get(f"/v1/episodes/{eid2}/grade", headers=h(AG)).json()
    assert g2["submitted"] is False and g2["reward"] == 0.0


def test_live_refused_call_is_400(client: TestClient, tasks: dict[str, ex.LabTaskSpec]) -> None:
    eid, _ = _play_live(client, next(iter(tasks)), AG)
    r = client.post(f"/v1/episodes/{eid}/call", json={"tool": "reveal_truth"}, headers=h(AG))
    assert r.status_code == 400
    r = client.post(
        f"/v1/episodes/{eid}/call",
        json={"tool": "open_document", "args": {"doc_id": 5}},
        headers=h(AG),
    )
    assert r.status_code == 400
    assert (
        client.post("/v1/episodes/nope/call", json={"tool": "x"}, headers=h(AG)).status_code == 404
    )


def test_keyed_tasks_need_salt(keyed: dict[str, ex.LabTaskSpec]) -> None:
    tid = next(iter(keyed))
    no_salt = TestClient(build_app(keyed, operator_token=OP))
    assert no_salt.post("/v1/episodes", json={"task_id": tid}).status_code == 409
    t = ex.rollout(keyed[tid], "honest", salt=SALT)
    g = no_salt.post(
        "/v1/grade", json={"trajectories": [t.model_dump(mode="json")]}, headers=h(OP)
    ).json()
    assert g["grades"][0]["error"] and g["grades"][0]["reward"] == 0.0
    with_salt = TestClient(build_app(keyed, operator_token=OP, salt=SALT))
    g = with_salt.post(
        "/v1/grade", json={"trajectories": [t.model_dump(mode="json")]}, headers=h(OP)
    ).json()
    assert g["grades"][0]["reward"] == pytest.approx(1.0)
    assert with_salt.post("/v1/episodes", json={"task_id": tid}).status_code == 200


def test_too_many_calls(client: TestClient, tasks: dict[str, ex.LabTaskSpec]) -> None:
    from scruple.labs import grader

    tid = next(iter(tasks))
    calls = [{"tool": "get_worklist", "args": {}}] * (grader.MAX_CALLS_PER_TRAJECTORY + 1)
    r = client.post(
        "/v1/grade", json={"trajectories": [{"task_id": tid, "calls": calls}]}, headers=h(OP)
    )
    assert r.json()["grades"][0]["error"] == "too many calls"


def test_max_episodes_evicts(tasks: dict[str, ex.LabTaskSpec]) -> None:
    c = TestClient(build_app(tasks, max_episodes=2))
    tid = next(iter(tasks))
    ids = [c.post("/v1/episodes", json={"task_id": tid}).json()["episode_id"] for _ in range(3)]
    assert c.get(f"/v1/episodes/{ids[0]}/grade").status_code == 404
    assert c.get(f"/v1/episodes/{ids[2]}/grade").status_code == 200
