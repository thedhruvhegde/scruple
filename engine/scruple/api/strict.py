"""Reject unknown inputs at the HTTP boundary.

Pydantic models with `extra="forbid"` cover JSON bodies. FastAPI itself ignores
two other kinds of unexpected input, which this dependency refuses with 422:

- query parameters the route does not declare (a typo like `?rule=` instead of
  `?rule_id=` would otherwise silently return unfiltered data), and
- a request body sent to a route that takes none.

`body_models` lists every model a route accepts, so a test can check that all of
them, nested models included, forbid extra fields.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterator

from fastapi import FastAPI, Request
from fastapi.dependencies.models import Dependant
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel


def _walk(dep: Dependant) -> Iterator[Dependant]:
    yield dep
    for sub in dep.dependencies:
        yield from _walk(sub)


def declared_query(route: APIRoute) -> set[str]:
    return {p.alias for d in _walk(route.dependant) for p in d.query_params}


RAW_BODY = "x-scruple-raw-body"
"""Mark a route with ``openapi_extra={RAW_BODY: True}`` when it reads the raw body
itself (e.g. signed webhooks, which must verify the exact bytes before parsing)."""


def takes_body(route: APIRoute) -> bool:
    if (route.openapi_extra or {}).get(RAW_BODY):
        return True
    return any(d.body_params for d in _walk(route.dependant))


def body_models(route: APIRoute) -> list[type[BaseModel]]:
    out: list[type[BaseModel]] = []
    for d in _walk(route.dependant):
        for p in d.body_params:
            ann = p.field_info.annotation
            if isinstance(ann, type) and issubclass(ann, BaseModel):
                out.append(ann)
    return out


async def reject_unknown_inputs(request: Request) -> None:
    route = request.scope.get("route")
    if not isinstance(route, APIRoute):  # pragma: no cover - mounts and plain routes
        return
    errors: list[dict[str, object]] = [
        {
            "type": "extra_forbidden",
            "loc": ("query", name),
            "msg": "Extra inputs are not permitted",
            "input": request.query_params[name],
        }
        for name in sorted(set(request.query_params) - declared_query(route))
    ]
    if not takes_body(route) and await request.body():
        errors.append(
            {
                "type": "extra_forbidden",
                "loc": ("body",),
                "msg": "This endpoint takes no request body",
                "input": None,
            }
        )
    if errors:
        raise RequestValidationError(errors)


MAX_ECHOED_INPUT = 1_000


def _finite(x: object) -> object:
    """`x` with every NaN or infinite float replaced by its text (JSON has no NaN)."""
    if isinstance(x, float) and not math.isfinite(x):
        return str(x)
    if isinstance(x, dict):
        return {k: _finite(v) for k, v in x.items()}
    if isinstance(x, list | tuple):
        return [_finite(v) for v in x]
    return x


async def validation_error_handler(_request: Request, exc: Exception) -> JSONResponse:
    """FastAPI's 422 body, made safe to encode. The stock handler echoes each error's
    input, and an input holding NaN or Infinity (Python's JSON parser accepts both)
    cannot be encoded, so such a request ended as a 500. An echoed input is also
    truncated, so a validation error never reflects a large body back."""
    assert isinstance(exc, RequestValidationError)
    errors: list[object] = []
    for e in list(exc.errors())[:50]:
        item = _finite(jsonable_encoder(e))
        if isinstance(item, dict) and "input" in item:
            text = json.dumps(item["input"], default=str)
            if len(text) > MAX_ECHOED_INPUT:
                item["input"] = text[:MAX_ECHOED_INPUT] + "..."
        errors.append(item)
    return JSONResponse(status_code=422, content={"detail": errors})


def install_validation_handler(app: FastAPI) -> None:
    app.add_exception_handler(RequestValidationError, validation_error_handler)
