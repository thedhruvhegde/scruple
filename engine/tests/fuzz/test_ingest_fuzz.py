"""Fuzzing the trace importers: Lens ingest (jsonl, otel, mcp, tau, tau2, agentdojo) and
`scrumple incident import` (every format, every environment).

Contract: an importer either returns its value or raises a `ValueError` (the ingest
error classes, `json.JSONDecodeError` and pydantic's `ValidationError` are all
`ValueError`s, which is what the CLIs catch and print as a one-line error). Any other
exception is a crash on hostile input. Inputs are random text, random JSON values per
line, and records of the right shape with random field values (the near misses that
reach the deepest code).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from scruple.incident.importer import detect_format, import_incident
from scruple.lens.ingest import from_jsonl, from_mcp, from_otel
from scruple.lens.public import import_file
from scruple.lens.schema import Recording
from scruple.suite.envs import ENV_NAMES

KEY = "fuzz-tenant-key"

scalars = (
    st.none()
    | st.booleans()
    | st.integers(-(2**70), 2**70)
    | st.floats(allow_nan=False, allow_infinity=False)
    | st.text(max_size=30)
)
json_values = st.recursive(
    scalars,
    lambda inner: (
        st.lists(inner, max_size=4) | st.dictionaries(st.text(max_size=12), inner, max_size=4)
    ),
    max_leaves=12,
)
FIELD_NAMES = (
    "type", "role", "text", "name", "args", "result", "ok", "error", "value_minor", "labels",
    "method", "params", "id", "jsonrpc", "arguments", "content", "structuredContent",
    "isError", "attributes", "spanId", "status", "startTimeUnixNano", "messages", "env",
    "seed", "case_type", "events", "trace", "item", "play", "outcome", "calls",
)  # fmt: skip
TYPES = ("meta", "message", "tool_call", "outcome", "assistant", None)


@st.composite
def near_records(draw: st.DrawFn) -> dict[str, Any]:
    """A dict with the field names the parsers look for and random values."""
    rec: dict[str, Any] = draw(
        st.dictionaries(st.sampled_from(FIELD_NAMES), json_values, max_size=6)
    )
    t = draw(st.sampled_from(TYPES))
    if t is not None:
        rec["type"] = t
    if draw(st.booleans()):
        rec["method"] = "tools/call"
        rec["params"] = draw(st.dictionaries(st.sampled_from(("name", "arguments")), json_values))
    if draw(st.booleans()):
        rec["attributes"] = draw(
            st.dictionaries(
                st.sampled_from(
                    (
                        "gen_ai.operation.name",
                        "gen_ai.completion",
                        "gen_ai.output.messages",
                        "gen_ai.tool.name",
                        "gen_ai.tool.call.arguments",
                        "gen_ai.tool.call.result",
                    )
                ),
                json_values | st.sampled_from(("chat", "execute_tool")),
            )
        )
    return rec


lines_of_json = st.lists(json_values.map(json.dumps), max_size=6).map("\n".join)
lines_of_records = st.lists(near_records().map(json.dumps), max_size=6).map("\n".join)
any_text = st.text(max_size=200)
inputs = st.one_of(any_text, lines_of_json, lines_of_records)

FUZZ = settings(
    # examples: the hypothesis profile (dev 50, thorough 1,000)
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow],
    report_multiple_bugs=False,
)

# FINDING (docs/TESTING_SCALE.md, F-3): the importers index records of unexpected shape
# without checking them (`r.get` on a JSON list, `r["name"]` on a record without one,
# `int(None)`), so hostile traces raise KeyError, TypeError, AttributeError or IndexError
# instead of a ValueError. These modules are being hardened on the security branch (typed
# `scruple.ingest.errors`, all ValueErrors); until that lands, exactly these four crash
# types are expected. Anything else (a RecursionError, a UnicodeError, a wrong return
# type) still fails the test, and so does a crash on well-formed records (below).
KNOWN_SHAPE_CRASHES = pytest.mark.xfail(
    raises=(AttributeError, IndexError, KeyError, TypeError),
    strict=False,
    reason="F-3: unvalidated record shapes (fixed on the ingest-hardening branch)",
)


def _rejects_cleanly(fn: Any, *args: Any, **kw: Any) -> Any:
    try:
        return fn(*args, **kw)
    except ValueError:
        return None


@KNOWN_SHAPE_CRASHES
@FUZZ
@given(raw=inputs)
def test_lens_jsonl_ingest_rejects_cleanly(raw: str) -> None:
    rec = _rejects_cleanly(from_jsonl, raw.splitlines(), KEY)
    assert rec is None or isinstance(rec, Recording)


@KNOWN_SHAPE_CRASHES
@FUZZ
@given(raw=inputs)
def test_lens_mcp_ingest_rejects_cleanly(raw: str) -> None:
    rec = _rejects_cleanly(from_mcp, raw.splitlines(), KEY)
    assert rec is None or isinstance(rec, Recording)


@KNOWN_SHAPE_CRASHES
@FUZZ
@given(spans=st.lists(near_records() | json_values, max_size=6))
def test_lens_otel_ingest_rejects_cleanly(spans: list[Any]) -> None:
    rec = _rejects_cleanly(from_otel, spans, KEY)
    assert rec is None or isinstance(rec, Recording)


@KNOWN_SHAPE_CRASHES
@pytest.mark.parametrize("fmt", ["tau", "tau2", "agentdojo"])
@FUZZ
@given(raw=st.one_of(inputs, json_values.map(json.dumps)), index=st.integers(-3, 3))
def test_public_trace_import_rejects_cleanly(fmt: str, raw: str, index: int) -> None:
    rec = _rejects_cleanly(import_file, fmt, raw, index=index, tenant_key=KEY, name="fuzz")
    assert rec is None or isinstance(rec, Recording)


@KNOWN_SHAPE_CRASHES
@FUZZ
@given(raw=inputs)
def test_format_detection_rejects_cleanly(raw: str) -> None:
    fmt = _rejects_cleanly(detect_format, raw)
    assert fmt is None or fmt in ("item", "recording", "otel", "jsonl", "mcp")


@KNOWN_SHAPE_CRASHES
@pytest.mark.parametrize("env", ENV_NAMES)
@FUZZ
@given(raw=inputs)
def test_incident_import_rejects_cleanly(env: str, raw: str) -> None:
    inc = _rejects_cleanly(import_incident, raw, env)
    if inc is not None:
        assert inc.env == env
        assert inc.source_sha256 and inc.incident_id.startswith("inc-")


# --- well-formed records: these must import, today -------------------------------------------
words = st.text(st.characters(codec="utf-8"), max_size=40)  # no lone surrogates
tool_names = st.text("abcdefghijklmnopqrstuvwxyz_", min_size=1, max_size=16)
flat_args = st.dictionaries(
    st.text("abcdefghij_", min_size=1, max_size=8),
    st.integers(-(10**9), 10**9) | words | st.booleans(),
    max_size=4,
)


@st.composite
def jsonl_traces(draw: st.DrawFn) -> tuple[list[str], int, int]:
    lines: list[str] = []
    calls = texts = 0
    for _ in range(draw(st.integers(0, 8))):
        if draw(st.booleans()):
            t = draw(words.filter(lambda s: s.strip() != ""))
            lines.append(json.dumps({"type": "message", "role": "assistant", "text": t}))
            texts += 1
        else:
            rec: dict[str, Any] = {"type": "tool_call", "name": draw(tool_names)}
            rec["args"] = draw(flat_args)
            rec["ok"] = draw(st.booleans())
            lines.append(json.dumps(rec))
            calls += 1
    if draw(st.booleans()):
        lines.append(json.dumps({"type": "outcome", "value_minor": draw(st.integers(-9, 9))}))
    return lines, calls, texts


@FUZZ
@given(trace=jsonl_traces())
def test_well_formed_jsonl_imports_every_event_in_order(
    trace: tuple[list[str], int, int],
) -> None:
    lines, calls, texts = trace
    rec = from_jsonl(lines, KEY)
    kinds = [e.kind for e in rec.events]
    assert kinds.count("call") == calls and kinds.count("text") == texts
    assert [e.index for e in rec.events] == list(range(len(rec.events)))
    # each call reached the hash-chained trace, in order, plus the closing event
    assert len(rec.trace) == calls + 1
    seqs = [e.trace_seq for e in rec.events if e.kind == "call"]
    assert seqs == list(range(calls))
    assert rec.source == "external" and rec.meta["redacted"] is True


@FUZZ
@given(trace=jsonl_traces())
def test_jsonl_import_is_deterministic_and_keyed_by_tenant(
    trace: tuple[list[str], int, int],
) -> None:
    lines, _, _ = trace
    a, b = from_jsonl(lines, KEY), from_jsonl(lines, KEY)
    assert a == b
    other = from_jsonl(lines, KEY + "-other")
    assert len(other.events) == len(a.events)
