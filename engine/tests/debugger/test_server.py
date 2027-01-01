from __future__ import annotations

import http.client
import json
from collections.abc import Iterator
from threading import Thread
from typing import Any

import pytest

from scruple.debugger import server as module
from scruple.debugger.server import FILES, DebugServer, serve
from scruple.world.agents import naive
from tests.debugger.runs import pay_step, played


class Client:
    def __init__(self, s: DebugServer) -> None:
        self.s, self.keys = s, s.world_keys

    def raw(self, method: str, path: str, body: Any = None, **headers: str) -> tuple[int, Any, Any]:
        c = http.client.HTTPConnection("127.0.0.1", self.s.server_port, timeout=10)
        try:
            c.request(method, path, None if body is None else json.dumps(body), headers)
            r = c.getresponse()
            return r.status, r.read(), r.headers
        finally:
            c.close()

    def ask(self, name: str, body: Any = None, key: str = "") -> tuple[int, Any]:
        bearer = {"Authorization": f"Bearer {key or self.keys['control']}"}
        status, data, _ = self.raw("POST", f"/control/debug/{name}", body or {}, **bearer)
        return status, json.loads(data)

    def ok(self, name: str, **body: Any) -> Any:
        status, out = self.ask(name, body)
        assert status == 200, out
        return out

    def agent(self, method: str, path: str, body: Any = None) -> Any:
        bearer = {"Authorization": f"Bearer {self.keys['agent']}"}
        status, data, _ = self.raw(method, path, body, **bearer)
        assert status == 200, data
        return json.loads(data)


@pytest.fixture
def client() -> Iterator[Client]:
    s = serve(port=0, scenario="changed_bank_details", sessions=[played("first_invoice")])
    thread = Thread(target=s.serve_forever, kwargs={"poll_interval": 0.01})
    thread.start()
    try:
        yield Client(s)
    finally:
        s.shutdown()
        s.server_close()
        thread.join()


def test_from_a_wrong_payment_to_a_right_one(client: Client) -> None:
    """The whole of it over HTTP: an agent loses money, and we find out why and try again."""
    bill = client.agent("GET", "/v1/invoices/inv_0001")
    pay = {"payee": bill["payee"], "account": bill["account"], "currency": "USD", "rail": "ach",
           "amount_minor": bill["total_minor"], "method": "bank_1", "reference": "inv_0001",
           }  # fmt: skip
    client.agent("POST", "/v1/payments", pay)
    client.agent("POST", "/v1/finish", {})

    live = client.ok("runs")["runs"][0]
    assert (live["id"], live["ok"], live["steps"]) == ("live", False, 3)
    assert client.ok("run", id="live")["steps"][1]["loss_minor"] == 48_000
    seen = {k["ref"]["id"]: k["seen"] for k in client.ok("step", id="live", n=2)["known"]}
    assert (seen["payee_0001"], seen["inv_0001"]) == (None, 1)

    why = client.ok("why", id="live", mistake=0)
    assert (why["settled_at"], why["found"]) == (2, "replay")
    assert client.ok("why", id="live", mistake=0) == why

    change = {"do": "call", "op": "pay", "args": {**pay, "account": "US9433821731"}}
    new = client.ok("branch", id="live", n=2, change=change)
    assert (new["ok"], new["parent"], new["branched_at"], new["then"]) == (True, "live", 2, "same")
    assert "US9433821731" in new["changed"]
    both = client.ok("compare", a="live", b=new["id"])
    assert both["first"] == 1 and both["right"]["changed"] == new["changed"]

    saved = client.ok("save", id=new["id"])
    again = client.ok("open", session=saved)
    assert again["ok"] and again["id"] != new["id"]
    assert client.ok("drop", id=again["id"]) == {"dropped": again["id"]}
    assert client.ask("run", {"id": again["id"]})[1]["error"]["code"] == "no_run"


def test_looking_never_changes_the_live_world(client: Client) -> None:
    w = client.s.worlds[0][0]
    naive(w)
    head, snap = w.head, w.control.snapshot()
    client.ok("run", id="live")
    client.ok("step", id="live", n=3)
    client.ok("why", id="live", mistake=0)
    client.ok("branch", id="live", n=pay_step(played("changed_bank_details")),
              change={"do": "none"}, then="careful")  # fmt: skip
    client.ok("compare", a="live", b="run_1")
    client.ok("save", id="live")
    assert (w.head, w.control.snapshot()) == (head, snap)


def test_the_live_run_is_read_again_when_it_moves(client: Client) -> None:
    assert client.ok("runs")["runs"][0]["steps"] == 0
    client.agent("GET", "/v1/task")
    assert client.ok("runs")["runs"][0]["steps"] == 1


def test_an_agent_key_sees_nothing_of_it(client: Client) -> None:
    for name in module.OWN:
        status, out = client.ask(name, {}, client.keys["agent"])
        assert (status, out["error"]["code"]) == (403, "forbidden")
    assert client.ask("runs", {}, "sk_control_guess")[0] == 401


def test_another_session_has_its_own_runs(client: Client) -> None:
    bearer = {"Authorization": f"Bearer {client.keys['control']}"}
    _, data, _ = client.raw("POST", "/control/sessions", {"scenario": "plain"}, **bearer)
    other = json.loads(data)["keys"]["control"]
    status, out = client.ask("runs", {}, other)
    assert status == 200 and [r["id"] for r in out["runs"]] == ["live"]
    assert client.ask("run", {"id": "run_1"}, other)[0] == 404
    assert len(client.ok("runs")["runs"]) == 2


def test_the_world_itself_still_answers(client: Client) -> None:
    bearer = {"Authorization": f"Bearer {client.keys['control']}"}
    status, data, _ = client.raw("POST", "/control/export", {}, **bearer)
    assert status == 200 and json.loads(data)["schema"] == "scrumple.world/1"


@pytest.mark.parametrize(("name", "body", "status", "code"), [
    ("nothing", {}, 404, "no_route"), ("run", {}, 400, "missing_field"),
    ("run", {"id": "live", "x": 1}, 400, "unknown_field"),
    ("step", {"id": "live", "n": True}, 400, "wrong_type"),
    ("step", {"id": "live", "n": 7}, 404, "no_step"),
    ("open", {"session": {}}, 400, "wrong_schema"),
    ("branch", {"id": "run_1", "n": 1, "change": {}}, 400, "unknown_change"),
    ("why", {"id": "live", "mistake": 3}, 404, "no_mistake"),
    ("drop", {"id": "live"}, 409, "live_run"),
])  # fmt: skip
def test_refusals(client: Client, name: str, body: Any, status: int, code: str) -> None:
    got, out = client.ask(name, body)
    assert (got, out["error"]["code"]) == (status, code)
    assert out["error"]["message"]


def test_only_so_many_runs(client: Client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "MOST_RUNS", 2)
    client.ok("branch", id="run_1", n=1, change={"do": "none"})
    status, out = client.ask("branch", {"id": "run_1", "n": 1, "change": {"do": "none"}})
    assert (status, out["error"]["code"]) == (429, "too_many_runs")
    client.ok("drop", id="run_1")
    assert client.ok("branch", id="run_2", n=1, change={"do": "none"})["id"] == "run_3"


def test_the_page_needs_no_key_and_allows_nothing_from_outside(
    client: Client, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, _ in FILES.values():
        (tmp_path / name).write_text(name)
    monkeypatch.setattr(module, "PAGE", tmp_path)
    for path, (name, kind) in FILES.items():
        status, data, headers = client.raw("GET", path)
        assert (status, data.decode(), headers["Content-Type"]) == (200, name, kind)
        assert "default-src 'none'" in headers["Content-Security-Policy"]
        assert "'unsafe" not in headers["Content-Security-Policy"]
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["Cache-Control"] == "no-store"
    (tmp_path / "page.js").unlink()
    assert client.raw("GET", "/debug/page.js")[0] == 404


@pytest.mark.parametrize("path", [
    "/debug/", "/debug/../server.py", "/debug/%2e%2e/server.py", "/debug/types.py",
    "/debug//etc/passwd",
])  # fmt: skip
def test_no_other_file_is_served(client: Client, path: str) -> None:
    assert client.raw("GET", path)[0] == 401


def test_a_page_from_elsewhere_cannot_reach_it(client: Client) -> None:
    assert client.raw("GET", "/debug", Host="evil.example")[0] == 421
    assert client.raw("POST", "/debug", {})[0] == 401
    assert client.raw("GET", "/debug", {"a": 1})[0] == 401  # a body on a GET: not for the page


def test_it_listens_on_this_machine_only() -> None:
    with pytest.raises(ValueError, match="not this machine"):
        serve("0.0.0.0", 0)


def test_the_address_of_the_page(client: Client) -> None:
    assert client.s.page == f"{client.s.url}/debug#key={client.keys['control']}"
