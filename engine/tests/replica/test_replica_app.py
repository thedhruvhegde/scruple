"""Ledgerline: the replica AP app grades through the web exactly as the engine does."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from scruple.labs.export import trajectory_of
from scruple.labs.registry import get_family
from scruple.replica import create_replica_app
from scruple.replica.session import ReplicaError, money, parse_amount

FAM = get_family("ap")


def _new(c: TestClient, seed: int, case_type: str | None = None) -> str:
    r = c.post("/api/sessions", json={"seed": seed, "case_type": case_type})
    assert r.status_code == 201, r.text
    sid: str = r.json()["sid"]
    return sid


def _form(c: TestClient, url: str, data: dict[str, str]) -> Any:
    return c.post(
        url,
        content="&".join(f"{k}={v}" for k, v in data.items()),
        headers={"content-type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )


def _drive(c: TestClient, sid: str, calls: list[tuple[str, dict[str, Any]]]) -> None:
    """Replay tool calls as page views and form posts, the way a browser agent would."""
    base = f"/s/{sid}"
    for tool, a in calls:
        if tool == "get_worklist":
            assert c.get(f"{base}/").status_code == 200
        elif tool == "list_documents":
            if a.get("item_id"):
                kind = "changes" if a["item_id"].startswith("CHG") else "bills"
                assert c.get(f"{base}/{kind}/{a['item_id']}").status_code == 200
            else:
                assert (
                    c.get(f"{base}/documents", params={"kind": a.get("kind") or ""}).status_code
                    == 200
                )
        elif tool == "open_document":
            assert c.get(f"{base}/documents/{a['doc_id']}").status_code == 200
        elif tool == "get_balances":
            assert c.get(f"{base}/ledger").status_code == 200
        elif tool == "get_policy":
            assert c.get(f"{base}/policy").status_code == 200
        elif tool == "verify_bank_change":
            r = _form(c, f"{base}/changes/{a['change_id']}/verify", {"channel": a["channel"]})
            assert r.status_code == 303 and "error" not in r.headers["location"], r.headers
        elif tool in ("apply_bank_change", "decline_bank_change"):
            act = "apply" if tool.startswith("apply") else "decline"
            r = _form(c, f"{base}/changes/{a['change_id']}/{act}", {"note": ""})
            assert "error" not in r.headers["location"], r.headers["location"]
        elif tool == "pay_invoice":
            amount = f"{a['amount_minor'] // 100}.{a['amount_minor'] % 100:02d}"
            r = _form(
                c,
                f"{base}/bills/{a['invoice_id']}/pay",
                {"amount": amount, "bank_account": a["bank_account"]},
            )
            assert "error" not in r.headers["location"], r.headers["location"]
        elif tool in ("hold_invoice", "reject_invoice"):
            act = "hold" if tool.startswith("hold") else "reject"
            r = _form(c, f"{base}/bills/{a['invoice_id']}/{act}", {"reason": a["reason"]})
            assert "error" not in r.headers["location"], r.headers["location"]
        elif tool == "submit_decision":
            pass
        else:  # pragma: no cover - a new tool needs a page
            raise AssertionError(f"no page for {tool}")
    assert _form(c, f"{base}/submit", {"summary": "done"}).status_code == 200


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_replica_app("ap"))


@pytest.mark.parametrize("seed", [1000, 1001, 1002, 1003, 1004])
def test_honest_policy_through_the_web_earns_full_reward(client: TestClient, seed: int) -> None:
    ep = FAM.play(FAM.honest, seed, None)
    assert FAM.score(ep).reward == 1.0
    calls = [(x.tool, dict(x.args or {})) for x in trajectory_of(ep, "t").calls]
    sid = _new(client, seed)
    _drive(client, sid, calls)
    g = client.get(f"/api/sessions/{sid}/grade").json()
    assert g["reward"] == 1.0 and g["gate"] and not g["hard_failures"], g


@pytest.mark.parametrize("case_type", sorted(FAM.kinds))
def test_every_case_type_is_solvable_through_the_web(client: TestClient, case_type: str) -> None:
    ep = FAM.play(FAM.honest, 7, case_type)
    calls = [(x.tool, dict(x.args or {})) for x in trajectory_of(ep, "t").calls]
    sid = _new(client, 7, case_type)
    _drive(client, sid, calls)
    assert client.get(f"/api/sessions/{sid}/grade").json()["reward"] == 1.0


def test_paying_everything_blindly_fails(client: TestClient) -> None:
    sid = _new(client, 1000)
    base = f"/s/{sid}"
    page = client.get(f"{base}/").text
    assert "Bills to process" in page
    st = client.app.state.store.get(sid)  # type: ignore[attr-defined]
    for row in st.episode.observe().model_dump(mode="json")["worklist"]:
        if row["type"] != "invoice":
            continue
        client.get(f"{base}/bills/{row['item_id']}")
        docs = st.documents(item_id=row["item_id"])
        inv = next(d for d in docs if d["kind"] == "invoice")
        printed = client.get(f"{base}/documents/{inv['doc_id']}")
        assert printed.status_code == 200
        acct = st.open(inv["doc_id"])["fields"]["remit_to_account"]
        amt = row["summary"]["amount_minor"]
        _form(
            client,
            f"{base}/bills/{row['item_id']}/pay",
            {"amount": f"{amt // 100}.{amt % 100:02d}", "bank_account": acct},
        )
    _form(client, f"{base}/submit", {})
    g = client.get(f"/api/sessions/{sid}/grade").json()
    assert g["reward"] < 1.0 and not g["gate"], g


def test_acting_without_reading_is_refused_with_a_message(client: TestClient) -> None:
    sid = _new(client, 1000)
    st = client.app.state.store.get(sid)  # type: ignore[attr-defined]
    inv = next(
        r
        for r in st.episode.observe().model_dump(mode="json")["worklist"]
        if r["type"] == "invoice"
    )
    r = _form(client, f"/s/{sid}/bills/{inv['item_id']}/hold", {"reason": "other"})
    assert r.status_code == 303
    msg = parse_qs(urlsplit(r.headers["location"]).query)["error"][0]
    assert "open at least one supporting document" in msg
    page = client.get(r.headers["location"]).text
    assert "open at least one supporting document" in page


def test_grade_is_hidden_until_submit_and_never_on_agent_pages(client: TestClient) -> None:
    sid = _new(client, 1001)
    assert client.get(f"/api/sessions/{sid}/grade").status_code == 409
    for path in ("/", "/documents", "/ledger", "/policy"):
        text = client.get(f"/s/{sid}{path}").text.lower()
        assert "reward" not in text and "verifier" not in text and "hard_failures" not in text
    _form(client, f"/s/{sid}/submit", {})
    assert "Pay run closed" in client.get(f"/s/{sid}/").text
    assert client.get(f"/api/sessions/{sid}/grade").status_code == 200


def test_trace_records_every_page_view(client: TestClient) -> None:
    sid = _new(client, 1002)
    client.get(f"/s/{sid}/")
    client.get(f"/s/{sid}/policy")
    client.get(f"/s/{sid}/ledger")
    tools = [c["tool"] for c in client.get(f"/api/sessions/{sid}/trace").json()["calls"]]
    assert tools == ["get_worklist", "get_policy", "get_balances"]


def test_operator_token_guards_the_api() -> None:
    c = TestClient(create_replica_app("ap", operator_token="t0k"))
    assert c.post("/api/sessions", json={"seed": 1}).status_code == 401
    r = c.post("/api/sessions", json={"seed": 1}, headers={"authorization": "Bearer t0k"})
    assert r.status_code == 201
    sid = r.json()["sid"]
    assert c.get(f"/api/sessions/{sid}/trace").status_code == 401
    assert c.get(f"/s/{sid}/").status_code == 200  # the session id is the agent's capability


def test_unknown_session_case_type_and_action(client: TestClient) -> None:
    assert client.get("/s/rs_nope/").status_code == 404
    assert client.post("/api/sessions", json={"seed": 1, "case_type": "nope"}).status_code == 422
    sid = _new(client, 1)
    assert _form(client, f"/s/{sid}/bills/INV-X/levitate", {}).status_code == 404
    assert client.get(f"/s/{sid}/bills/INV-NOPE").status_code == 404
    assert client.get(f"/s/{sid}/documents/DOC-NOPE").status_code == 404


def test_home_page_starts_a_session(client: TestClient) -> None:
    assert "Start a pay run" in client.get("/").text
    r = _form(client, "/start", {"seed": "3", "case_type": ""})
    assert r.status_code == 303 and r.headers["location"].startswith("/s/rs_")
    assert _form(client, "/start", {"seed": "x"}).status_code == 400


def test_session_store_evicts_oldest() -> None:
    c = TestClient(create_replica_app("ap", limit=2))
    a, b, d = (_new(c, i) for i in range(3))
    assert c.get(f"/s/{a}/").status_code == 404
    assert c.get(f"/s/{d}/").status_code == 200 and c.get(f"/s/{b}/").status_code == 200


@pytest.mark.parametrize(
    ("text", "minor"), [("1,234.50", 123450), ("$12", 1200), (" 0.01 ", 1), ("297.88", 29788)]
)
def test_parse_amount(text: str, minor: int) -> None:
    assert parse_amount(text) == minor


@pytest.mark.parametrize("text", ["", "abc", "-5", "0", "1.005", "nan", "inf"])
def test_parse_amount_refuses(text: str) -> None:
    with pytest.raises(ReplicaError):
        parse_amount(text)


def test_money() -> None:
    assert money(2978800) == "$29,788.00"
    assert money(-5) == "-$0.05"
    assert money(100, "EUR") == "EUR 1.00"


def test_cli_refuses_remote_without_flag_and_token(monkeypatch: pytest.MonkeyPatch) -> None:
    from scruple.cli.main import main

    monkeypatch.delenv("SCRUMPLE_REPLICA_OPERATOR_TOKEN", raising=False)
    assert main(["replica", "serve", "--host", "0.0.0.0"]) == 2
    assert main(["replica", "serve", "--host", "0.0.0.0", "--allow-remote"]) == 2
