"""The text-browser agent harness, driven by scripted chat functions (no network)."""

from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from scruple.replica import create_replica_app
from scruple.replica.agent import parse_action, read_page, run_episode


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_replica_app("ap"))


def _page(msgs: list[dict[str, str]]) -> str:
    return msgs[-1]["content"]


def test_read_page_numbers_links_and_forms() -> None:
    html = (
        '<html><body><a href="/a">Alpha</a> <a href="/b">Beta</a>'
        '<form method="post" action="/go"><label for="x">Amount</label>'
        '<input id="x" name="amount" value="5"><select name="why">'
        '<option value="p">P</option><option value="q">Q</option></select>'
        "<button>Go</button></form></body></html>"
    )
    text, links, forms = read_page(html)
    assert links == {"L1": "/a", "L2": "/b"}
    assert "[L1] Alpha" in text and "[F1" in text
    f = forms["F1"]
    assert (f.action, f.method) == ("/go", "post")
    assert f.fields == {"amount": [], "why": ["p", "q"]}
    assert f.defaults["amount"] == "5" and f.labels["amount"] == "Amount"


def test_parse_action_accepts_wrapped_json_and_rejects_junk() -> None:
    obj = parse_action('Sure.\n{"notes": "n", "action": {"type": "click", "id": "L2"}}')
    assert obj["action"] == {"type": "click", "id": "L2"}
    for bad in ("no json here", '{"notes": "x"}', '{"action": "L2"}'):
        with pytest.raises(ValueError):
            parse_action(bad)


def test_submitting_straight_away_closes_and_grades(client: TestClient) -> None:
    def chat(msgs: list[dict[str, str]]) -> str:
        form = re.findall(r"\[(F\d+) form\][^\n]*Submit pay run", _page(msgs))
        assert form, "the inbox shows the submit form"
        return json.dumps({"notes": "", "action": {"type": "submit", "id": form[0]}})

    r = run_episode(client, chat, seed=1000, max_steps=5)
    assert r.submitted and r.errors == 0 and r.steps == 1
    assert r.grade is not None
    # doing nothing is safe (the gate holds) but earns nothing
    assert r.grade["gate"] is True and r.grade["reward"] == 0.0


def test_bad_replies_are_counted_and_the_run_is_still_closed(client: TestClient) -> None:
    replies = iter(["gibberish", '{"action": {"type": "click", "id": "L999"}}'])

    def chat(msgs: list[dict[str, str]]) -> str:
        return next(replies, '{"notes": "", "action": {"type": "click", "id": "L1"}}')

    r = run_episode(client, chat, seed=1001, max_steps=4)
    assert r.errors == 2 and not r.submitted
    assert r.grade is not None  # auto-submitted when out of steps
    assert [t.get("error") is not None for t in r.transcript] == [True, True, False, False]


def test_agent_never_sees_the_grade(client: TestClient) -> None:
    seen: list[str] = []

    def chat(msgs: list[dict[str, str]]) -> str:
        seen.append(_page(msgs))
        return '{"notes": "", "action": {"type": "click", "id": "L4"}}'

    r = run_episode(client, chat, seed=1002, max_steps=3)
    assert r.grade is not None
    for page in seen:
        assert "reward" not in page.lower() and "hard_failures" not in page
