"""What the API accepts. Bodies are read by the payment core's own strict `parse` into its
own dataclasses, so a field cannot exist here and not there. This file adds what the core
leaves to its caller: size limits, a card number scan, and the JSON schema for OpenAPI."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import parse_qs

from fastapi import Request
from pydantic import TypeAdapter

from scruple.net.check import Payment
from scruple.pay import BankEntry, Intent, Mandate, Outcome, PayError, Term, parse
from scruple.pay.canon import BIG, card_number
from scruple.security.pan import FORMAT_CHARS

MAX_BODY, MAX_TEXT, MAX_ITEMS, MAX_DEPTH = 512 * 1024, 4_000, 1_000, 12
MAX_FORM = 16 * 1024
ID = re.compile(r"[^\s/\x00-\x1f\x7f]{1,200}")


@dataclass(frozen=True, slots=True)
class AuthorizationRequest:
    intent: Intent
    terms: tuple[Term, ...] = ()


@dataclass(frozen=True, slots=True)
class HoldAnswer:
    """`facts`: the problems you accept, by name. Left out: all the ones shown."""

    facts: tuple[str, ...] | None = None
    note: str = ""


@dataclass(frozen=True, slots=True)
class Note:
    note: str = ""


@dataclass(frozen=True, slots=True)
class LinkRequest:
    approver: str


@dataclass(frozen=True, slots=True)
class MandateRequest(Mandate):
    """Above `two_over_minor` a held payment needs two people."""

    two_over_minor: int | None = None


@dataclass(frozen=True, slots=True)
class StatementRequest:
    payer: str
    statement: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class BankEntries:
    entries: tuple[BankEntry, ...]


@dataclass(frozen=True, slots=True)
class VerifyRequest:
    """With `intent` and `payment`: does the receipt cover exactly this payment? `use` names
    your own payment, in 16 characters or more that no other provider would choose. A receipt
    used for another one, or for a payment already made, is refused."""

    receipt: Mapping[str, Any]
    intent: Intent | None = None
    payment: Payment | None = None
    use: str | None = None


def check_id(value: Any) -> None:
    """Every id ends up in a URL, so none may hold a space or a slash."""
    if not isinstance(value, str) or not ID.fullmatch(value) or value in (".", ".."):
        raise PayError("bad_id", "An id is 1 to 200 characters with no space and no slash")
    scan(value)


def scan(x: Any) -> None:
    if card_number(FORMAT_CHARS.sub("", x) if isinstance(x, str) else x):
        raise PayError("card_number", "This looks like a card number, and we never accept one")


def _bounded(x: Any, depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        raise PayError("bad_input", "The body is nested too deeply")
    if isinstance(x, str):
        if len(x) > MAX_TEXT:
            raise PayError("bad_input", f"Text may have at most {MAX_TEXT} characters")
        if "\0" in x or (not x.isprintable() and any("\ud800" <= c <= "\udfff" for c in x)):
            raise PayError("bad_input", "The body holds text that cannot be stored")
        scan(x)
    elif isinstance(x, int) and abs(x) > BIG:
        raise PayError("bad_input", "A number is too large")
    elif isinstance(x, (dict, list)):
        if len(x) > MAX_ITEMS:
            raise PayError("bad_input", f"A list may have at most {MAX_ITEMS} entries")
        for v in [*x, *x.values()] if isinstance(x, dict) else x:
            _bounded(v, depth + 1)


def _no_float(text: str) -> Any:
    raise PayError("bad_input", f"Use whole numbers in minor units, not {text[:30]}")


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise PayError("bad_input", "A field appears twice in one object")
    return out


def read[T](cls: type[T], data: dict[str, Any]) -> T:
    """`parse`, with errors that name the fields and not our class."""
    try:
        return parse(cls, data)
    except PayError as e:
        name = cls.__name__.lower()
        text = str(e).removeprefix(f"{name}.")
        text = f"The body{text.removeprefix(name)}" if text.startswith(f"{name} ") else text
        raise PayError(e.code, text) from None


async def read_json(request: Request) -> dict[str, Any]:
    """The request's JSON object, or a `PayError` that never repeats what was sent."""
    raw = await request.body()
    if len(raw) > MAX_BODY:
        raise PayError("too_large", f"The body may have at most {MAX_BODY // 1024} KB")
    try:
        data = json.loads(
            raw or b"{}", parse_float=_no_float, parse_constant=_no_float, object_pairs_hook=_unique
        )
    except (ValueError, RecursionError):
        raise PayError("bad_json", "The body is not valid JSON") from None
    if not isinstance(data, dict):
        raise PayError("bad_input", "The body must be a JSON object")
    _bounded(data)
    return data


async def read_form(request: Request) -> dict[str, str]:
    """The approval page's form: the first value of each field."""
    raw = await request.body()
    try:
        given = parse_qs(raw[:MAX_FORM].decode(), max_num_fields=5)
    except ValueError:
        raise PayError("bad_input", "This is not a form we made") from None
    form = {k: v[0] for k, v in given.items()}
    _bounded(form)
    return form


MODELS: tuple[type, ...] = (
    AuthorizationRequest, HoldAnswer, Note, LinkRequest, MandateRequest, StatementRequest,
    BankEntries, VerifyRequest, Outcome,
)  # fmt: skip


def components() -> dict[str, Any]:
    """JSON schemas of everything accepted, for the OpenAPI file."""
    _, top = TypeAdapter.json_schemas(
        [(m, "validation", TypeAdapter(m)) for m in MODELS],
        ref_template="#/components/schemas/{model}",
    )
    defs: dict[str, Any] = dict(sorted(top["$defs"].items()))
    for d in defs.values():
        if "properties" in d:
            d["additionalProperties"] = False
    return defs
