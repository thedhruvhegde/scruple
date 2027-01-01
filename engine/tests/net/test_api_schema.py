"""What the API refuses before anybody looks at it, and that it refuses without a 500."""

from __future__ import annotations

from dataclasses import fields

import pytest
from hypothesis import given
from hypothesis import strategies as st

from scruple.net import schema
from scruple.pay import Mandate

from .api import World, intent


@pytest.fixture(scope="module")
def world() -> World:
    return World(tenants=("acme",)).set_up()


def post(world: World, raw: bytes | str) -> tuple[int, dict[str, str]]:
    key = world.tokens["acme", "agent"].get_secret_value()
    r = world.http.post("/v1/authorizations", content=raw, headers={"X-API-Key": key})
    return r.status_code, r.json()["error"]


@pytest.mark.parametrize(
    ("raw", "status", "code", "says"),
    [
        ("{", 400, "bad_json", "not valid JSON"),
        (b"\xff\xfe", 400, "bad_json", "not valid JSON"),
        ("[1]", 422, "bad_input", "must be a JSON object"),
        ('{"intent": 1.5}', 422, "bad_input", "whole numbers"),
        ('{"intent": NaN}', 422, "bad_input", "whole numbers"),
        ('{"intent": 1, "intent": 2}', 422, "bad_input", "twice"),
        ('{"x": 99999999999999999999}', 422, "bad_input", "too large"),
        ('{"x": ' + "9" * 5_000 + "}", 400, "bad_json", ""),
        ("[" * 100_000, 400, "bad_json", ""),
        ('{"a":' * 20 + "1" + "}" * 20, 422, "bad_input", "nested"),
        ('{"x": "' + "a" * 5_000 + '"}', 422, "bad_input", "characters"),
        ('{"x": "\\u0000"}', 422, "bad_input", "cannot be stored"),
        ('{"x": "\\ud800"}', 422, "bad_input", "cannot be stored"),
        ('{"x": [' + "1," * 1_000 + "1]}", 422, "bad_input", "entries"),
        ('{"x": "' + "a" * 600_000 + '"}', 413, "too_large", "KB"),
        ('{"extra": 1}', 422, "bad_input", "The body has unknown fields: extra"),
    ],
)
def test_a_bad_body_gets_a_plain_answer(
    world: World, raw: str, status: int, code: str, says: str
) -> None:
    got, error = post(world, raw)
    assert (got, error["code"]) == (status, code)
    assert says in error["message"]


@pytest.mark.parametrize(
    "bad",
    [{"amount_minor": "4200"}, {"amount_minor": True}, {"amount": 1}, {"lines": [{"item": 1}]},
     {"facts": {"owed": 1}}],
)  # fmt: skip
def test_an_intent_is_read_strictly(world: World, bad: dict[str, object]) -> None:
    status, out = world.call("agent", "POST", "/v1/authorizations", {"intent": intent() | bad})
    assert status in (409, 422) and out["error"]["message"]


@pytest.mark.parametrize("id", ["a b", "a/b", "", "x" * 201, "a\nb", ".."])
def test_an_id_that_cannot_be_in_an_address_is_refused(world: World, id: str) -> None:
    status, out = world.call("agent", "POST", "/v1/authorizations", {"intent": intent(id)})
    assert (status, out["error"]["code"]) == (422, "bad_id")


@pytest.mark.parametrize(
    "text", ["4242424242424242", "card 4242 4242 4242 4242", "4242\u200b424242424242"]
)
@pytest.mark.parametrize("field", ["purpose", "method", "reference", "id"])
def test_a_card_number_is_refused_and_not_repeated(world: World, field: str, text: str) -> None:
    status, out = world.call(
        "agent", "POST", "/v1/authorizations", {"intent": intent() | {field: text}}
    )
    assert (status, out["error"]["code"]) == (422, "card_number")
    assert "4242" not in str(out)


def test_a_card_number_in_an_address_is_refused(world: World) -> None:
    status, out = world.call("erp", "PUT", "/v1/records/invoice/4242424242424242", {})
    assert (status, out["error"]["code"]) == (422, "card_number")


@given(
    st.recursive(
        st.none() | st.booleans() | st.integers() | st.floats() | st.text(max_size=20),
        lambda x: st.lists(x, max_size=3) | st.dictionaries(st.text(max_size=8), x, max_size=3),
    )
)
def test_nothing_sent_as_an_intent_breaks_the_server(x: object) -> None:
    import json

    status, error = post(SHARED, json.dumps({"intent": x}))
    assert 400 <= status < 500 and error["code"]


SHARED = World(tenants=("acme",))


def test_the_schema_has_the_fields_of_the_core() -> None:
    parts = schema.components()
    known = {f.name for f in fields(Mandate)} | {"two_over_minor"}
    assert set(parts["MandateRequest"]["properties"]) == known
    assert {"Intent", "Term", "Outcome", "BankEntry", "Payment"} <= set(parts)
    assert not parts["Intent"]["additionalProperties"]
