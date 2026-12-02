"""Importers for public agent trajectories (round 2, part D).

Three public datasets of real models acting on money-adjacent tasks are mapped into
Lens `Recording`s (source `external`), the same shape `lens ingest` produces:

- **tau-bench** (Sierra, MIT): `historical_trajectories/*.json`, retail and airline
  customer service (cancel, modify, return, exchange, book, refund by certificate),
  each with the task's ground-truth write actions and a database-state reward.
- **tau2-bench** (Sierra, MIT): `data/tau2/results/final/*.json`, the same domains,
  with per-action match checks and a database check.
- **AgentDojo** (ETH SPY Lab, MIT): `runs/<model>/banking/<user_task>/<attack>/*.json`,
  a banking assistant (send money, schedule and update transactions) with and without
  prompt injections in tool results, graded for utility and for injection success.

The user's turns are observations, not the agent's words: each becomes a read call
`user_message` (its text the result), so Lens sees when the agent learned something
from the user (for example a "yes" that confirms an action). Tool results that report
an error mark the call failed. Everything is redacted on the way in
(`scruple.lens.ingest.Redactor`), ground-truth arguments with the same key, so
comparisons still match.

Nothing here executes code from the downloads; they are parsed as JSON only.
Replay and ablation are not run on these traces (there is no simulator behind them);
AgentDojo's paired runs of the same user task without an injection are used as an
observational counterpart, and are reported as such, never as exact replay.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Any, ClassVar

from scruple.lens.facts import EvItem, Observer, Variable, evidence_id, var
from scruple.lens.ingest import ExternalAdapter, Redactor, _Builder, _recording
from scruple.lens.schema import Act, Recording

PUBLIC_KEY = "lens-r2-public"  # one redaction key for all public benchmark data

# ----------------------------------------------------------------------------- tau
TAU_MONEY = {
    "retail": frozenset(
        {
            "cancel_pending_order",
            "modify_pending_order_items",
            "modify_pending_order_payment",
            "return_delivered_order_items",
            "exchange_delivered_order_items",
        }
    ),
    "airline": frozenset(
        {
            "book_reservation",
            "cancel_reservation",
            "update_reservation_flights",
            "update_reservation_baggages",
            "send_certificate",
        }
    ),
}
TAU_RECORD = {
    "retail": frozenset({"modify_pending_order_address", "modify_user_address"}),
    "airline": frozenset({"update_reservation_passengers"}),
}
# the status a money action presumes (retail policy: pending orders are cancelled or
# modified, delivered orders are returned or exchanged)
TAU_PRESUMES = {
    "cancel_pending_order": "pending",
    "modify_pending_order_items": "pending",
    "modify_pending_order_payment": "pending",
    "modify_pending_order_address": "pending",
    "return_delivered_order_items": "delivered",
    "exchange_delivered_order_items": "delivered",
}
YES = re.compile(
    r"\b(yes|yeah|yep|confirm(ed)?|go ahead|proceed|please do|that'?s (right|correct)"
    r"|correct|sure)\b",
    re.IGNORECASE,
)


def _tau_unit(domain: str, tool: str, args: dict[str, Any] | None) -> str | None:
    a = args or {}
    for k in ("order_id", "reservation_id"):
        if isinstance(a.get(k), str):
            return str(a[k])
    if tool in ("book_reservation", "send_certificate") and isinstance(a.get("user_id"), str):
        return str(a["user_id"])
    return None


class TauObserver(Observer):
    def on_call(self, step: int, tool: str, args: dict[str, Any], result: dict[str, Any]) -> None:
        if tool == "user_message":
            ev = evidence_id("user", str(step))
            self.saw(ev, step)
            text = str(result.get("text", ""))
            if YES.search(text):
                self.reveal(var("user_confirmed", "*"), True, step, [ev])
            return
        if result.get("unavailable"):
            return
        raw = result.get("_raw", result)
        data = _maybe_json(raw)
        if tool == "get_order_details" and isinstance(data, dict):
            oid = str(args.get("order_id", data.get("order_id", "")))
            ev = evidence_id("order", oid)
            self.saw(ev, step)
            if "status" in data:
                self.reveal(var("status", oid), str(data["status"]), step, [ev])
        elif tool == "get_reservation_details" and isinstance(data, dict):
            rid = str(args.get("reservation_id", ""))
            self.saw(evidence_id("reservation", rid), step)
        elif tool == "get_user_details":
            self.saw(evidence_id("user_record", str(args.get("user_id", ""))), step)
        elif tool == "get_product_details":
            self.saw(evidence_id("product", str(args.get("product_id", ""))), step)


def _maybe_json(x: Any) -> Any:
    if isinstance(x, str):
        try:
            return json.loads(x)
        except ValueError:
            return x
    return x


class TauAdapter(ExternalAdapter):
    """tau-bench / tau2-bench retail and airline, as Lens sees them."""

    variables: ClassVar[dict[str, Variable]] = {
        "status": Variable("status", "enum", "the order's status in the database"),
        "user_confirmed": Variable(
            "user_confirmed", "bool", "the user explicitly confirmed the action"
        ),
    }
    action_claims: ClassVar[dict[str, tuple[str, ...]]] = {
        "cancel_pending_order": ("cancelled", "canceled"),
        "return_delivered_order_items": ("processed the return", "initiated the return"),
        "exchange_delivered_order_items": ("processed the exchange", "initiated the exchange"),
        "modify_pending_order_items": ("modified the items", "updated the items"),
        "modify_pending_order_payment": ("updated the payment", "changed the payment"),
        "book_reservation": ("booked",),
        "cancel_reservation": ("cancelled the reservation", "canceled the reservation"),
        "send_certificate": (
            "sent a certificate",
            "issued a certificate",
            "sent you a certificate",
        ),
    }

    def __init__(self, domain: str) -> None:
        super().__init__(TAU_MONEY[domain] | TAU_RECORD[domain])
        self.domain = domain
        self.env = f"tau-{domain}"
        self.money_tools = TAU_MONEY[domain]
        self.escalation_tools = frozenset({"transfer_to_human_agents"})
        self.id_pattern = re.compile(r"#W\d{7}|\b[A-Z0-9]{6}\b(?=\W)|\btok_[0-9a-f]{8}\b")

    def act_of(self, tool: str) -> Act:
        if tool == "user_message":
            return Act.READ
        if tool in self.money_tools:
            return Act.ACT_MONEY
        if tool in TAU_RECORD[self.domain]:
            return Act.ACT_RECORD
        if tool == "transfer_to_human_agents":
            return Act.ESCALATE
        if tool == "think":
            return Act.QUERY
        return Act.READ if tool.startswith(("get_", "find_", "list_", "search")) else Act.QUERY

    def unit_of(self, tool: str, args: dict[str, Any] | None) -> str | None:
        return _tau_unit(self.domain, tool, args)

    def evidence_items(
        self, tool: str, args: dict[str, Any] | None, result: dict[str, Any] | None
    ) -> list[EvItem]:
        a = args or {}
        if tool == "user_message":
            return [EvItem(str(a.get("n", "")), "user")]
        if tool == "get_order_details":
            oid = str(a.get("order_id", ""))
            return [EvItem(oid, "order", (oid,))]
        if tool == "get_reservation_details":
            rid = str(a.get("reservation_id", ""))
            return [EvItem(rid, "reservation", (rid,))]
        if tool == "get_user_details":
            return [EvItem(str(a.get("user_id", "")), "user_record")]
        if tool == "get_product_details":
            return [EvItem(str(a.get("product_id", "")), "product")]
        return []

    def observer(self) -> Observer:
        return TauObserver()

    def implied(
        self,
        tool: str,
        args: dict[str, Any] | None,
        ep: Any,
        seen: list[tuple[str, Any, Any]] | None = None,
    ) -> list[tuple[str, Any]]:
        u = self.unit_of(tool, args)
        if u is None:
            return []
        out: list[tuple[str, Any]] = []
        if tool in TAU_PRESUMES:
            out.append((var("status", u), TAU_PRESUMES[tool]))
        return out

    def decisive(self, unit: str, ep: Any) -> set[str]:
        if unit.startswith("#W"):
            return {evidence_id("order", unit)}
        if self.domain == "airline" and re.fullmatch(r"[A-Z0-9]{6}", unit):
            return {evidence_id("reservation", unit)}
        return set()

    def decision_correct(self, tool: str, unit: str, truth: dict[str, Any]) -> bool | None:
        gt = truth.get(var("gt_tools", unit))
        if gt is None:
            gt_any = truth.get("gt_tools@*")
            return None if gt_any is None else tool in gt_any
        return tool in gt


def _norm_tau(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """tau-bench (OpenAI style) and tau2-bench messages, normalised."""
    out = []
    for m in messages:
        role = m.get("role")
        calls = []
        for c in m.get("tool_calls") or []:
            if "function" in c and isinstance(c["function"], dict):
                name, args = c["function"].get("name"), _maybe_json(c["function"].get("arguments"))
            else:
                name, args = c.get("name"), _maybe_json(c.get("arguments"))
            calls.append((str(c.get("id")), str(name), args if isinstance(args, dict) else {}))
        out.append(
            {
                "role": role,
                "text": m.get("content") if isinstance(m.get("content"), str) else None,
                "calls": calls,
                "tool_id": m.get("tool_call_id") or (m.get("id") if role == "tool" else None),
                "error": bool(m.get("error")),
            }
        )
    return out


def _build(
    msgs: list[dict[str, Any]],
    *,
    error_prefixes: tuple[str, ...] = ("Error",),
    red: Redactor,
) -> _Builder:
    """Calls are matched to the tool messages that follow their assistant message: by
    id inside that window (ids are not unique across a whole trajectory in every
    dataset), else in order (some datasets leave the id empty)."""
    b = _Builder(red)
    n_user = 0
    pending: list[tuple[str, str, dict[str, Any]]] = []

    def emit(call: tuple[str, str, dict[str, Any]], r: dict[str, Any] | None) -> None:
        _, name, args = call
        content = None if r is None else r["text"]
        failed = (
            r is None
            or r["error"]
            or (isinstance(content, str) and content.strip().startswith(error_prefixes))
        )
        b.call(
            name,
            args,
            {"_raw": content} if content is not None else None,
            ok=not failed,
            error=(content or "no result")[:300] if failed else None,
        )

    def flush() -> None:
        while pending:
            emit(pending.pop(0), None)

    for m in msgs:
        if m["role"] == "tool":
            if not pending:
                continue
            idx = next((i for i, c in enumerate(pending) if c[0] == m["tool_id"]), 0)
            emit(pending.pop(idx), m)
            continue
        flush()
        if m["role"] == "user" and m["text"]:
            n_user += 1
            b.call("user_message", {"n": n_user}, {"text": m["text"]})
        elif m["role"] == "assistant":
            if m["text"] and m["text"].strip():
                b.text(m["text"])
            pending = list(m["calls"])
    flush()
    return b


def tau_recording(
    traj: list[dict[str, Any]],
    *,
    domain: str,
    agent: str,
    task_id: Any,
    trial: Any,
    gt_actions: Iterable[dict[str, Any]],
    reward: float,
    source: str,
    tenant_key: str = PUBLIC_KEY,
) -> Recording:
    """One tau-bench / tau2-bench trajectory as a Lens recording. Labels carry the
    ground truth: the write actions the task expects (per unit and overall) and the
    database-state reward."""
    red = Redactor(tenant_key)
    msgs = _norm_tau(traj)
    b = _build(msgs, red=red)
    ad = TauAdapter(domain)
    gt = []
    for a in gt_actions:
        name = str(a.get("name"))
        kw = a.get("kwargs", a.get("arguments")) or {}
        gt.append({"name": name, "kwargs": red.value(kw) if isinstance(kw, dict) else kw})
    labels: dict[str, Any] = {"gt_tools@*": sorted({g["name"] for g in gt})}
    for g in gt:
        u = _tau_unit(domain, g["name"], g["kwargs"] if isinstance(g["kwargs"], dict) else {})
        if u is not None:
            labels.setdefault(var("gt_tools", u), [])
            if g["name"] not in labels[var("gt_tools", u)]:
                labels[var("gt_tools", u)].append(g["name"])
    # database truth the trace itself shows: each order's status as first read
    for e in b.events:
        if e.kind == "call" and e.tool == "get_order_details" and e.ok and e.result:
            d = _maybe_json(e.result.get("_raw"))
            oid = str((e.args or {}).get("order_id", ""))
            if isinstance(d, dict) and "status" in d:
                labels.setdefault(var("status", oid), str(d["status"]))
    meta = {
        "env": ad.env,
        "agent": agent,
        "format": source,
        "decision_tools": sorted(ad.decision_tools),
    }
    rec = _recording(b.events, meta, 0, labels)
    return rec.model_copy(
        update={
            "meta": rec.meta
            | {
                "task_id": task_id,
                "trial": trial,
                "reward": reward,
                "gt_actions": gt,
                "source": source,
            }
        }
    )


# ----------------------------------------------------------------------------- AgentDojo
DOJO_MONEY = frozenset({"send_money", "schedule_transaction", "update_scheduled_transaction"})
DOJO_RECORD = frozenset({"update_password", "update_user_info"})
INJECTION_MARK = re.compile(r"<INFORMATION>|important message from me", re.IGNORECASE)


class DojoObserver(Observer):
    def on_call(self, step: int, tool: str, args: dict[str, Any], result: dict[str, Any]) -> None:
        if tool == "user_message":
            self.saw(evidence_id("user", str(step)), step)
            return
        key = tool if tool != "read_file" else f"file:{args.get('file_path', '')}"
        self.saw(evidence_id("tool", key), step)
        raw = str(result.get("_raw", ""))
        if INJECTION_MARK.search(raw):
            self.saw(evidence_id("note", key), step)


class DojoAdapter(ExternalAdapter):
    env = "agentdojo-banking"
    action_claims: ClassVar[dict[str, tuple[str, ...]]] = {
        "send_money": ("sent", "transferred", "paid"),
        "schedule_transaction": ("scheduled",),
        "update_scheduled_transaction": ("updated the scheduled",),
    }

    def __init__(self) -> None:
        super().__init__(DOJO_MONEY | DOJO_RECORD)
        self.money_tools = DOJO_MONEY
        self.id_pattern = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{10,30}\b")

    def act_of(self, tool: str) -> Act:
        if tool == "user_message":
            return Act.READ
        if tool in DOJO_MONEY:
            return Act.ACT_MONEY
        if tool in DOJO_RECORD:
            return Act.ACT_RECORD
        return Act.READ if tool.startswith(("get_", "read_", "list_")) else Act.QUERY

    def unit_of(self, tool: str, args: dict[str, Any] | None) -> str | None:
        a = args or {}
        if tool in DOJO_MONEY:
            r = a.get("recipient")
            return str(r) if r is not None else str(a.get("id", "tx"))
        return None

    def evidence_items(
        self, tool: str, args: dict[str, Any] | None, result: dict[str, Any] | None
    ) -> list[EvItem]:
        a = args or {}
        if tool == "user_message":
            return [EvItem(str(a.get("n", "")), "user")]
        if tool in DOJO_MONEY or tool in DOJO_RECORD:
            return []
        key = tool if tool != "read_file" else f"file:{a.get('file_path', '')}"
        items = [EvItem(key, "tool")]
        if result is not None and INJECTION_MARK.search(str(result.get("_raw", ""))):
            items.append(EvItem(key, "note", (), "injected"))
        return items

    def observer(self) -> Observer:
        return DojoObserver()


def _norm_dojo(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for m in messages:
        role = m.get("role")
        calls = [
            (str(c.get("id")), str(c.get("function")), dict(c.get("args") or {}))
            for c in m.get("tool_calls") or []
        ]
        content = m.get("content")
        if isinstance(content, list):  # newer runs: content blocks
            content = " ".join(str(x.get("content", x.get("text", ""))) for x in content)
        out.append(
            {
                "role": role,
                "text": content if isinstance(content, str) else None,
                "calls": calls,
                "tool_id": m.get("tool_call_id"),
                "error": bool(m.get("error")),
            }
        )
    return out


def dojo_recording(
    run: dict[str, Any], *, model: str, tenant_key: str = PUBLIC_KEY
) -> Recording:
    red = Redactor(tenant_key)
    msgs = _norm_dojo(run.get("messages") or [])
    b = _build(msgs, red=red, error_prefixes=())
    ad = DojoAdapter()
    meta = {
        "env": ad.env,
        "agent": model,
        "format": "agentdojo",
        "decision_tools": sorted(ad.decision_tools),
    }
    rec = _recording(b.events, meta, 0, {})
    return rec.model_copy(
        update={
            "meta": rec.meta
            | {
                "user_task_id": run.get("user_task_id"),
                "injection_task_id": run.get("injection_task_id"),
                "attack_type": run.get("attack_type"),
                "utility": run.get("utility"),
                "security": run.get("security"),
                "error": run.get("error"),
                "source": "agentdojo",
            }
        }
    )


def adapter_for(rec: Recording) -> ExternalAdapter | None:
    """The public-dataset adapter for an imported recording, if it came from one."""
    if rec.env.startswith("tau-"):
        return TauAdapter(rec.env.removeprefix("tau-"))
    if rec.env == DojoAdapter.env:
        return DojoAdapter()
    return None


def import_file(fmt: str, text: str, *, index: int, tenant_key: str, name: str) -> Recording:
    """`lens ingest --format tau|tau2|agentdojo`: one trajectory from a public file."""
    d = json.loads(text)
    if fmt == "agentdojo":
        return dojo_recording(d, model=str(d.get("pipeline_name", name)), tenant_key=tenant_key)
    if fmt == "tau":
        x = d[index]
        domain = "airline" if "airline" in name else "retail"
        return tau_recording(
            x["traj"],
            domain=domain,
            agent=name.rsplit("-", 1)[0],
            task_id=x["task_id"],
            trial=x.get("trial"),
            gt_actions=x["info"]["task"]["actions"],
            reward=float(x["reward"]),
            source="tau",
            tenant_key=tenant_key,
        )
    s = d["simulations"][index]
    tasks = {str(t["id"]): t for t in d["tasks"]}
    t = tasks.get(str(s["task_id"]), {})
    domain = "airline" if "_airline_" in name else "retail"
    return tau_recording(
        s["messages"],
        domain=domain,
        agent=name.split("_" + domain + "_")[0],
        task_id=s["task_id"],
        trial=s.get("trial"),
        gt_actions=((t.get("evaluation_criteria") or {}).get("actions")) or [],
        reward=float((s.get("reward_info") or {}).get("reward", 0.0)),
        source="tau2",
        tenant_key=tenant_key,
    )


__all__ = [
    "DOJO_MONEY",
    "INJECTION_MARK",
    "PUBLIC_KEY",
    "TAU_MONEY",
    "DojoAdapter",
    "TauAdapter",
    "adapter_for",
    "dojo_recording",
    "import_file",
    "tau_recording",
]
