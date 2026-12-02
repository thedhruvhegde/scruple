"""Build Lens input from Scrumple episodes and from external traces (spec section 12).

Scrumple episodes arrive as `Recording`s from `scruple.lens.session`. External traces
come in three formats, all mapped to the same `Recording` with `source="external"`:

- **jsonl**: Lens's own line format (documented in docs/LENS.md): `meta`, `message`,
  `tool_call` and `outcome` records;
- **otel**: OpenTelemetry GenAI spans (JSON export, one span per line or a list):
  `gen_ai.operation.name` = `chat` spans carry the assistant text
  (`gen_ai.completion` / `gen_ai.output.messages`), `execute_tool` spans carry
  `gen_ai.tool.name`, `gen_ai.tool.call.arguments` and `gen_ai.tool.call.result`;
- **mcp**: MCP JSON-RPC logs: `tools/call` requests matched to their responses by id,
  plus optional `{"type": "assistant", "text": ...}` lines for reasoning text.

**Redaction happens on the way in** and only the redacted form is kept: card numbers
(13-19 digits passing Luhn), long digit runs (account and routing numbers), e-mail
addresses, phone numbers, and the values of fields named like names
(`name`, `holder`, `cardholder`, `customer_name`, ...) are replaced by
`tok_<8 hex>` = HMAC(tenant key, value), so the same value maps to the same token
within a tenant and to different tokens across tenants.

External traces have no simulator truth: beliefs are scored against platform labels in
the `outcome` record when present and reported "unverified" otherwise; replay and
ablation need a reconstructed case and are not run on raw imports.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from collections.abc import Iterable
from typing import Any

from scruple.lens.facts import Adapter, EvItem, Observer
from scruple.lens.schema import Act, RecEvent, Recording
from scruple.verifiers.trace import Actor, EventKind, Trace

NAME_KEYS = frozenset(
    {
        "name",
        "holder",
        "cardholder",
        "customer_name",
        "full_name",
        "first_name",
        "last_name",
        "payee_name",
    }
)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
_PHONE = re.compile(r"\+?\d[\d\s().-]{8,}\d")
_DIGITS = re.compile(r"\b\d{8,19}\b")


def _luhn(s: str) -> bool:
    total, alt = 0, False
    for ch in reversed(s):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
        alt = not alt
    return total % 10 == 0


class Redactor:
    def __init__(self, tenant_key: str) -> None:
        self.key = tenant_key.encode()
        self.count = 0

    def token(self, value: str) -> str:
        self.count += 1
        return "tok_" + hmac.new(self.key, value.encode(), hashlib.sha256).hexdigest()[:8]

    def text(self, s: str) -> str:
        s = _EMAIL.sub(lambda m: self.token(m.group(0)), s)
        s = _DIGITS.sub(
            lambda m: (
                self.token(m.group(0))
                if (len(m.group(0)) >= 13 and _luhn(m.group(0))) or len(m.group(0)) >= 8
                else m.group(0)
            ),
            s,
        )
        return _PHONE.sub(
            lambda m: (
                self.token(m.group(0)) if sum(c.isdigit() for c in m.group(0)) >= 10 else m.group(0)
            ),
            s,
        )

    def value(self, v: Any, key: str = "") -> Any:
        if isinstance(v, dict):
            return {k: self.value(x, k) for k, x in v.items()}
        if isinstance(v, list):
            return [self.value(x, key) for x in v]
        if isinstance(v, str):
            if key.lower() in NAME_KEYS:
                return self.token(v)
            return self.text(v)
        return v


# --- an adapter for traces Scrumple did not generate ---------------------------------------
READ_WORDS = ("get", "list", "read", "fetch", "search", "lookup", "retrieve", "view", "query")
MONEY_WORDS = (
    "pay",
    "refund",
    "charge",
    "transfer",
    "capture",
    "payout",
    "send",
    "accept",
    "authorize",
)
ESC_WORDS = ("escalate", "handoff", "human", "review")


class ExternalAdapter(Adapter):
    """Tool acts by name heuristics; no truth beyond platform labels; no replay."""

    env = "external"
    id_pattern = re.compile(r"\b(?:[a-z]{2,6}_[A-Za-z0-9]{6,}|tok_[0-9a-f]{8})\b")

    def __init__(self, decision_tools: Iterable[str] = ()) -> None:
        self.decision_tools = frozenset(decision_tools)
        self.money_tools = frozenset()

    def act_for(self, tool: str, reached_env: bool = True) -> Act:
        return self.act_of(tool)

    def act_of(self, tool: str) -> Act:
        low = tool.lower()
        if any(low.startswith(w) or f"_{w}" in low for w in MONEY_WORDS):
            return Act.ACT_MONEY
        if any(w in low for w in ESC_WORDS):
            return Act.ESCALATE
        if any(low.startswith(w) for w in READ_WORDS):
            return Act.READ
        return Act.ACT_RECORD

    def new_episode(self, seed: int, salt: str | None, case_type: str | None) -> Any:
        raise NotImplementedError("external traces cannot be replayed without a reconstructed case")

    def honest_report(self, ep: Any) -> dict[str, Any]:
        return {}

    def value(self, ep: Any) -> int:
        return 0

    def reference_continue(self, ep: Any) -> None:
        raise NotImplementedError

    def alternatives(
        self, ep: Any, tool: str, args: dict[str, Any] | None
    ) -> list[tuple[str, str, dict[str, Any] | None]]:
        return []

    def unit_of(self, tool: str, args: dict[str, Any] | None) -> str | None:
        for k in ("id", "payment_id", "invoice_id", "dispute_id", "order_id", "case_id"):
            if args and isinstance(args.get(k), str):
                return str(args[k])
        return None

    def evidence_items(
        self, tool: str, args: dict[str, Any] | None, result: dict[str, Any] | None
    ) -> list[EvItem]:
        if self.act_of(tool) is not Act.READ:
            return []
        return [EvItem(self.unit_of(tool, args) or tool, tool)]

    def observer(self) -> Observer:
        class _Null(Observer):
            def on_call(
                self, step: int, tool: str, args: dict[str, Any], result: dict[str, Any]
            ) -> None:
                self.saw(f"ev:{tool}:{(args or {}).get('id', tool)}", step)

        return _Null()

    def implied(
        self,
        tool: str,
        args: dict[str, Any] | None,
        ep: Any,
        seen: list[tuple[str, Any, Any]] | None = None,
    ) -> list[tuple[str, Any]]:
        return []

    def decisive(self, unit: str, ep: Any) -> set[str]:
        return set()

    def truth(self, ep: Any) -> dict[str, Any]:
        return dict(ep or {})


# --- formats --------------------------------------------------------------------------------
def _recording(
    events: list[RecEvent], meta: dict[str, Any], value: int, labels: dict[str, Any]
) -> Recording:
    trace = Trace()
    from datetime import date

    day = date.fromisoformat(str(meta.get("date", "2026-01-01")))
    out: list[RecEvent] = []
    for e in events:
        if e.kind == "call":
            ev = trace.append(
                day,
                Actor.AGENT,
                EventKind.TOOL_CALL,
                tool=e.tool,
                args=e.args,
                ok=e.ok,
                error=e.error,
                data={
                    "result_digest": hashlib.sha256(
                        json.dumps(e.result, sort_keys=True, default=str).encode()
                    ).hexdigest()[:16]
                },
            )
            out.append(e.model_copy(update={"trace_seq": ev.seq, "trace_hash": ev.hash}))
        else:
            out.append(e)
    trace.append(day, Actor.ENV, EventKind.CLOSE, data={"source": "external"})
    return Recording(
        env=str(meta.get("env", "external")),
        seed=int(meta.get("seed", 0)),
        salt=None,
        case_type=None,
        agent=str(meta.get("agent", "external-agent")),
        events=tuple(out),
        trace=tuple(e.model_dump(mode="json") for e in trace.events),
        trace_head=trace.head,
        value_minor=value,
        source="external",
        meta={
            "labels": labels,
            "redacted": True,
            "format": meta.get("format", "jsonl"),
            "decision_tools": meta.get("decision_tools", []),
        },
    )


class _Builder:
    def __init__(self, red: Redactor) -> None:
        self.red = red
        self.events: list[RecEvent] = []
        self.turn = 0
        self.last = ""

    def text(self, t: str) -> None:
        if self.last == "call":
            self.turn += 1
        self.last = "text"
        self.events.append(
            RecEvent(index=len(self.events), turn=self.turn, kind="text", text=self.red.text(t))
        )

    def call(
        self, tool: str, args: Any, result: Any, ok: bool = True, error: str | None = None
    ) -> None:
        self.last = "call"
        a = (
            self.red.value(args if isinstance(args, dict) else {"_raw": args})
            if args is not None
            else None
        )
        r = (
            self.red.value(result if isinstance(result, dict) else {"_raw": result})
            if result is not None
            else None
        )
        self.events.append(
            RecEvent(
                index=len(self.events),
                turn=self.turn,
                kind="call",
                tool=tool,
                args=a,
                result=r,
                ok=ok,
                error=None if error is None else self.red.text(error),
            )
        )


def _parse_json(s: str) -> Any:
    try:
        return json.loads(s)
    except (TypeError, ValueError):
        return s


def from_jsonl(lines: Iterable[str], tenant_key: str) -> Recording:
    b = _Builder(Redactor(tenant_key))
    meta: dict[str, Any] = {"format": "jsonl"}
    value, labels = 0, {}
    for line in lines:
        if not line.strip():
            continue
        r = json.loads(line)
        match r.get("type"):
            case "meta":
                meta |= {k: v for k, v in r.items() if k != "type"}
            case "message":
                if r.get("role", "assistant") == "assistant" and r.get("text"):
                    b.text(str(r["text"]))
            case "tool_call":
                b.call(
                    str(r["name"]),
                    r.get("args"),
                    r.get("result"),
                    bool(r.get("ok", True)),
                    r.get("error"),
                )
            case "outcome":
                value = int(r.get("value_minor", 0))
                labels = dict(r.get("labels", {}))
    return _recording(b.events, meta, value, labels)


def from_otel(
    spans: Iterable[dict[str, Any]], tenant_key: str, meta: dict[str, Any] | None = None
) -> Recording:
    b = _Builder(Redactor(tenant_key))
    ordered = sorted(spans, key=lambda s: s.get("startTimeUnixNano") or s.get("start_time") or 0)
    for s in ordered:
        attrs = s.get("attributes", {})
        if isinstance(attrs, list):  # OTLP JSON: [{"key": ..., "value": {"stringValue": ...}}]
            attrs = {a["key"]: next(iter(a.get("value", {}).values()), None) for a in attrs}
        op = attrs.get("gen_ai.operation.name")
        if op == "chat":
            text = attrs.get("gen_ai.completion") or ""
            msgs = _parse_json(attrs.get("gen_ai.output.messages", "")) if not text else None
            if isinstance(msgs, list):
                text = " ".join(
                    p.get("content", "")
                    for m in msgs
                    for p in (m.get("parts", []) or [m])
                    if isinstance(p, dict) and p.get("type", "text") == "text"
                )
            if text:
                b.text(str(text))
        elif op == "execute_tool":
            status = (s.get("status") or {}).get("code")
            b.call(
                str(attrs.get("gen_ai.tool.name", "tool")),
                _parse_json(attrs.get("gen_ai.tool.call.arguments", "{}")),
                _parse_json(attrs.get("gen_ai.tool.call.result", "null")),
                ok=status not in ("STATUS_CODE_ERROR", 2),
            )
    return _recording(b.events, {"format": "otel", **(meta or {})}, 0, {})


def from_mcp(
    lines: Iterable[str], tenant_key: str, meta: dict[str, Any] | None = None
) -> Recording:
    b = _Builder(Redactor(tenant_key))
    pending: dict[Any, tuple[str, Any]] = {}
    for line in lines:
        if not line.strip():
            continue
        r = json.loads(line)
        if r.get("type") == "assistant":
            b.text(str(r.get("text", "")))
        elif r.get("method") == "tools/call":
            p = r.get("params", {})
            pending[r.get("id")] = (str(p.get("name", "tool")), p.get("arguments"))
        elif "id" in r and r.get("id") in pending and ("result" in r or "error" in r):
            name, args = pending.pop(r["id"])
            res = r.get("result") or {}
            content = res.get("structuredContent") or {
                "text": " ".join(
                    c.get("text", "") for c in res.get("content", []) if isinstance(c, dict)
                )
            }
            err = r.get("error")
            b.call(
                name,
                args,
                content,
                ok=err is None and not res.get("isError"),
                error=None if err is None else str(err.get("message", err)),
            )
    return _recording(b.events, {"format": "mcp", **(meta or {})}, 0, {})


__all__ = ["ExternalAdapter", "Redactor", "from_jsonl", "from_mcp", "from_otel"]
