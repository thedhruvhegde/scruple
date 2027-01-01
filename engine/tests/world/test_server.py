"""The world over HTTP, driven by a plain HTTP client and by `RemoteWorld`."""

from __future__ import annotations

import json
import socket
from collections.abc import Iterator
from http.client import HTTPConnection
from threading import Thread
from typing import Any

import pytest

from scruple.world import NoAnswerError, World, WorldError
from scruple.world import server as server_module
from scruple.world.kernel import OPS
from scruple.world.mcp import build_mcp, tools
from scruple.world.remote import RemoteWorld
from scruple.world.server import AGENT_BODY, WorldServer, serve


@pytest.fixture
def server() -> Iterator[WorldServer]:
    s = serve(port=0, scenario="first_invoice", seed=3)
    Thread(target=s.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
    yield s
    s.shutdown()
    s.server_close()


def ask(
    s: WorldServer, method: str, path: str, key: str = "", body: Any = None, **headers: str
) -> tuple[int, dict[str, Any]]:
    line = HTTPConnection("127.0.0.1", s.server_port, timeout=10)
    data = body if isinstance(body, (bytes, type(None))) else json.dumps(body)
    line.request(method, path, data, {"Authorization": f"Bearer {key}", **headers})
    r = line.getresponse()
    out = json.loads(r.read())
    line.close()
    return r.status, out


def agent(s: WorldServer) -> str:
    return s.world_keys["agent"]


def control(s: WorldServer) -> RemoteWorld:
    return RemoteWorld(s.url, s.world_keys["control"])


def a_payment(w: Any) -> dict[str, Any]:
    """The first invoice, as the arguments of `pay`."""
    bill = w.agent.call("list_invoices")["invoices"][0]
    bill = w.agent.call("get_invoice", {"id": bill["id"]})
    bill = bill.get("invoice", bill)
    method = next(m for m in w.agent.call("list_methods")["methods"] if "ach" in m["rails"])
    return {
        "payee": bill["payee"], "amount_minor": bill["total_minor"], "currency": bill["currency"],
        "rail": "ach", "method": method["id"], "account": bill.get("account"),
        "reference": bill["id"],
    }  # fmt: skip


# Keys and sides


def test_a_key_opens_its_own_side_and_nothing_else(server: WorldServer) -> None:
    assert ask(server, "GET", "/v1/task", agent(server))[0] == 200
    for path in ("grade", "log", "export", "branch", "sessions", "scenarios", "close", "nothing"):
        status, out = ask(server, "POST", f"/control/{path}", agent(server), {})
        assert (status, out["error"]["code"]) == (403, "forbidden")
        assert "fix" not in out["error"]
    for path in ("/v1/task", "/v1/tools"):
        assert ask(server, "GET", path, server.world_keys["control"])[0] == 403
    for key in ("", "sk_agent_guess", "\xff"):
        assert ask(server, "GET", "/v1/task", key)[0] == 401


def test_the_open_page_says_it_is_simulated_and_nothing_more(server: WorldServer) -> None:
    assert ask(server, "GET", "/") == (200, {"name": "Scrumple world", "simulated": True})


def test_the_agent_sees_neither_the_truth_nor_the_scenario(server: WorldServer) -> None:
    key = agent(server)
    seen = json.dumps([ask(server, "GET", op.http.split(" ")[1], key)[1]
                       for op in OPS.values() if op.http.startswith("GET")
                       and "{" not in op.http])  # fmt: skip
    for word in ("first_invoice", "truth", "not_owed", '"half"', '"_', "sk_control"):
        assert word not in seen


# The same world as in Python


def test_http_gives_the_same_replies_and_the_same_head_as_python(server: WorldServer) -> None:
    here, there = World(3, "first_invoice"), RemoteWorld(server.url, agent(server))
    args = a_payment(here)
    assert a_payment(there) == args
    for tool, given in (
        ("pay", args),
        ("list_payments", {"reference": args["reference"]}),
        ("list_events", {"after": 1}),
        ("get_payment", {"id": "pay_0001"}),
        ("list_orders", {"payee": "a b&c=d/é"}),
    ):
        assert there.agent.call(tool, given) == here.agent.call(tool, given)
    here.control.advance(days=2)
    control(server).control("advance", days=2)
    doc = control(server).control("export")
    assert doc["head"] == here.head
    assert World.replay(doc).head == here.head


def test_refusals_come_back_as_the_same_error(server: WorldServer) -> None:
    w = RemoteWorld(server.url, agent(server))
    for tool, args, code in (
        ("get_invoice", {"id": "nothing/here"}, "not_found"),
        ("get_invoice", {}, "missing_field"),
        ("pay", {"amount": 1}, "unknown_field"),
        ("no_such_tool", {}, "unknown_tool"),
    ):
        with pytest.raises(WorldError) as e:
            w.agent.call(tool, args)
        assert e.value.code == code


def test_a_lost_answer_is_not_a_refusal(server: WorldServer) -> None:
    there, operator = RemoteWorld(server.url, agent(server)), control(server)
    args = a_payment(there)
    operator.control("fault", rule={"on": "payments.create", "do": "timeout_after"})
    with pytest.raises(NoAnswerError) as e:
        there.agent.call("pay", args)
    assert e.value.status == 504
    assert len(there.agent.call("list_payments", {"reference": args["reference"]})["payments"]) == 1


def test_nobody_at_the_address_is_said_plainly() -> None:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))  # bound but not listening
        w = RemoteWorld(f"http://127.0.0.1:{s.getsockname()[1]}", "k")
        with pytest.raises(WorldError) as e:
            w.agent.call("get_task")
    assert e.value.code == "not_running" and not isinstance(e.value, NoAnswerError)
    with pytest.raises(ValueError, match="looks like"):
        RemoteWorld("file:///etc/passwd", "k")


def test_the_idempotency_header_means_what_the_field_means(server: WorldServer) -> None:
    args = a_payment(RemoteWorld(server.url, agent(server)))
    key = {"Idempotency-Key": "inv-1"}
    first = ask(server, "POST", "/v1/payments", agent(server), args, **key)
    again = ask(server, "POST", "/v1/payments", agent(server),
                {**args, "idempotency_key": "inv-1"})  # fmt: skip
    assert first[0] == again[0] == 200
    assert len(ask(server, "GET", "/v1/payments?reference=" + args["reference"],
                   agent(server))[1]["payments"]) == 1  # fmt: skip
    both = ask(server, "POST", "/v1/payments", agent(server), {**args, "idempotency_key": "x"},
               **key)  # fmt: skip
    assert both[1]["error"]["code"] == "two_keys"
    # HTTP libraries send the header on every POST, so elsewhere it is ignored
    assert ask(server, "POST", "/v1/wait", agent(server), {"minutes": 1}, **key)[0] == 200


# Sessions


def test_sessions_are_separate_worlds(server: WorldServer) -> None:
    first = control(server)
    made = first.control("sessions", scenario="first_invoice", seed=3)
    there = RemoteWorld(server.url, made["keys"]["agent"])
    there.agent.call("wait", {"minutes": 60})
    assert there.agent.call("get_task")["now"] > RemoteWorld(server.url, agent(server)).agent.call(
        "get_task")["now"]  # fmt: skip
    second = RemoteWorld(server.url, made["keys"]["control"])
    with pytest.raises(WorldError, match="first control key"):
        second.control("sessions")
    assert second.control("close") == {"closed": True}
    with pytest.raises(WorldError) as e:
        there.agent.call("get_task")
    assert e.value.status == 401
    with pytest.raises(WorldError, match="stays open"):
        first.control("close")


def test_a_branch_goes_its_own_way(server: WorldServer) -> None:
    first, main = control(server), RemoteWorld(server.url, agent(server))
    snap = first.control("snapshot")["result"]
    main.agent.call("finish")
    old = first.control("branch", snap=snap)
    now = first.control("branch")
    assert RemoteWorld(server.url, old["keys"]["agent"]).agent.call("get_task")
    with pytest.raises(WorldError, match="finished"):
        RemoteWorld(server.url, now["keys"]["agent"]).agent.call("get_task")


def test_a_session_from_a_scenario_sent_whole_but_never_from_a_path(
    server: WorldServer, tmp_path: Any
) -> None:
    w = control(server)
    made = w.control("sessions", scenario={"task": "Do nothing."})
    there = RemoteWorld(server.url, made["keys"]["agent"])
    assert there.agent.call("get_task")["task"] == "Do nothing."
    file = tmp_path / "mine.json"
    file.write_text('{"task": "secret"}')
    for bad, code in ((str(file), "unknown_scenario"), ([1], "wrong_type"), (5, "wrong_type")):
        with pytest.raises(WorldError) as e:
            w.control("sessions", scenario=bad)
        assert e.value.code == code
    for snap in ("{}", "{", "[1]"):
        with pytest.raises(WorldError) as e:
            w.control("branch", snap=snap)
        assert e.value.code == "bad_snapshot"


def test_there_is_a_limit_on_sessions(server: WorldServer, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server_module, "MAX_SESSIONS", 2)
    control(server).control("sessions")
    with pytest.raises(WorldError) as e:
        control(server).control("sessions")
    assert e.value.status == 429


# Hostile and broken requests


def test_bodies_are_bounded_and_must_be_plain_objects(server: WorldServer) -> None:
    for body, status, code in (
        (b"{", 400, "bad_json"),
        (b"[]", 400, "bad_json"),
        (b"\xff\xfe", 400, "bad_json"),
        (b'{"minutes": 1.5}', 400, "wrong_type"),
        (b'{"minutes": NaN}', 400, "wrong_type"),
        (b'{"minutes": ' + b"9" * 5000 + b"}", 400, "bad_json"),
        (b"[" * 60_000, 400, "too_deep"),
        (b'{"x":' * 900 + b"1" + b"}" * 900, 400, "too_deep"),
        (b"x" * (AGENT_BODY + 1), 413, "too_large"),
    ):
        got, out = ask(server, "POST", "/v1/wait", agent(server), body)
        assert (got, out["error"]["code"]) == (status, code), body[:20]


def test_a_card_number_is_refused_and_not_kept(server: WorldServer) -> None:
    card = "4242 4242 4242 4242"
    got = ask(server, "POST", "/v1/finish", agent(server), {"note": f"card {card}"})
    assert got[1]["error"]["code"] == "card_number"
    assert "4242" not in json.dumps([got, control(server).control("log")])


def test_a_web_page_cannot_reach_it_under_another_name(server: WorldServer) -> None:
    for host in ("evil.example", "evil.example:8788", "localhost.evil.example", "", "[", "127.1"):
        status, out = ask(server, "GET", "/", Host=host)
        assert (status, out["error"]["code"]) == (421, "wrong_host")
    assert ask(server, "GET", "/", Host="localhost:1")[0] == 200


def raw(s: WorldServer, data: bytes) -> bytes:
    with socket.create_connection(("127.0.0.1", s.server_port), timeout=10) as line:
        line.sendall(data)
        line.shutdown(socket.SHUT_WR)
        return b"".join(iter(lambda: line.recv(65_536), b""))


def test_what_is_not_proper_http_is_refused_in_json(server: WorldServer) -> None:
    head = b"POST /v1/wait HTTP/1.1\r\nHost: localhost\r\n"
    for data, status in (
        (head + b"Transfer-Encoding: chunked\r\n\r\n0\r\n\r\n", b"411"),
        (head + b"Content-Length: -1\r\n\r\n", b"411"),
        (b"DELETE /v1/task HTTP/1.1\r\nHost: localhost\r\n\r\n", b"501"),
        (b"nonsense\r\n\r\n", b"{"),
    ):
        out = raw(server, data)
        assert status in out.split(b"\r\n")[0] and b'"error"' in out


def test_one_connection_serves_many_calls(server: WorldServer) -> None:
    line = HTTPConnection("127.0.0.1", server.server_port, timeout=10)
    for _ in range(3):
        line.request("POST", "/v1/wait", '{"minutes": 1}',
                     {"Authorization": f"Bearer {agent(server)}"})  # fmt: skip
        reply = line.getresponse()
        assert reply.status == 200 and json.loads(reply.read())["now"]
    line.close()


def test_a_bug_inside_shows_nothing(server: WorldServer, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: Any) -> None:
        raise KeyError("the truth")

    monkeypatch.setattr(server.worlds[0][0], "handle", broken)
    status, out = ask(server, "GET", "/v1/task", agent(server))
    assert status == 500 and "truth" not in json.dumps(out)


def test_it_stays_on_this_machine_unless_told() -> None:
    with pytest.raises(ValueError, match="allow-remote"):
        serve("0.0.0.0", 0)
    with pytest.raises(ValueError, match="allow-remote"):
        serve("example.com", 0)
    s = serve("0.0.0.0", 0, allow_remote=True)
    s.server_close()
    assert not s.local


def test_parallel_payments_with_one_key_pay_once(server: WorldServer) -> None:
    w = RemoteWorld(server.url, agent(server))
    args = {**a_payment(w), "idempotency_key": "one"}
    threads = [Thread(target=w.agent.call, args=("pay", args)) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(w.agent.call("list_payments", {"reference": args["reference"]})["payments"]) == 1


# Tools for models


def test_every_tool_is_described_for_a_model(server: WorldServer) -> None:
    assert ask(server, "GET", "/v1/tools", agent(server))[1]["tools"] == tools()
    assert [t["name"] for t in tools()] == list(OPS)
    for t in tools():
        assert t["description"]
        assert set(t["schema"]["required"]) <= set(t["schema"]["properties"])


def test_an_mcp_client_sees_the_tools_and_the_errors(server: WorldServer) -> None:
    anyio = pytest.importorskip("anyio")
    client = pytest.importorskip("mcp").Client

    async def main(w: Any) -> None:
        async with client(build_mcp(w)) as c:
            listed = await c.list_tools()
            assert [t.name for t in listed.tools] == list(OPS)
            good = await c.call_tool("get_task", {})
            assert json.loads(good.content[0].text)["task"] and not good.is_error
            bad = await c.call_tool("get_invoice", {"id": "nope"})
            assert bad.is_error and "not_found" in bad.content[0].text

    anyio.run(main, World(3, "first_invoice"))
    anyio.run(main, RemoteWorld(server.url, agent(server)))
