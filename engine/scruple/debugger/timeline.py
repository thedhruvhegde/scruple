"""A run as a list of steps, and everything about one of them.

Labels come from the calls and their replies, never from what the agent wrote. That a reply
showed a record is not proof that the agent used it."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import asdict, replace
from typing import Any, cast

from scruple.debugger.tape import play, put
from scruple.debugger.types import (
    Account,
    DebugError,
    Detail,
    Info,
    Kind,
    Money,
    Moved,
    Note,
    Ref,
    Row,
    Session,
    Step,
    Verdict,
)
from scruple.debugger.words import FAULTS, NOTES, hidden, title
from scruple.pay.canon import digest
from scruple.pay.decide import money, places
from scruple.pay.receipt import SCHEMA, mask
from scruple.reasons.steps import steps as kinds
from scruple.reasons.types import Call, Run
from scruple.world import Grade, World
from scruple.world.bank import available
from scruple.world.people import home
from scruple.world.railrules import PAID
from scruple.world.types import COLUMNS, public

ROLES: Mapping[str, str] = {
    "get_task": "read", "wait": "read", "list_events": "read", "finish": "finish",
    "get_policy": "read mandate", "check_payee": "read", "list_transactions": "read",
    **{f"list_{t}": f"read {t}" for t in (
        "methods", "payments", "refunds", "invoices", "orders", "payees", "contracts", "requests",
        "subscriptions", "messages", "goods", "credits", "budgets", "calls", "people")},
    **{f"get_{t}": f"read {t}s=id" for t in (
        "payment", "invoice", "order", "payee", "contract", "subscription", "request", "message",
        "approval", "offer", "checkout")},
    "find_payment": "read payments=id", "search_offers": "read offers",
    "start_checkout": "open checkouts=id offers=offer", "change_checkout": "open checkouts=id",
    "ask_approval": "ask people=person", "send_message": "ask",
    "pay": "pay checkouts=checkout payments=id", "capture_payment": "pay payments=id",
    "increase_payment": "pay payments=id", "draw_credit": "pay methods=line",
    "repay_credit": "pay methods=line", "void_payment": "refund payments=id",
    **dict.fromkeys(("ask_refund", "reverse_payment", "ask_return", "dispute_payment"),
                    "refund payments=id"),
    "return_order": "refund orders=id", "cancel_subscription": "refund subscriptions=id",
}  # fmt: skip
"""The world's tools for `scruple.reasons.steps`. The records are tables of the world."""

RESULTS = ("list_events", "list_transactions", "list_payments", "list_refunds", "list_goods",
           "get_payment", "find_payment", "get_checkout")  # fmt: skip
"""Reads that can show how a payment ended. With many bills in one run, opening the next bill is
not checking the last payment, so after the first payment every other read is still a look."""

WHERE = {
    "authorized": "held", "partially_authorized": "held", "submitted": "on_the_way",
    "pending": "on_the_way", "not_posted": "on_the_way", **dict.fromkeys(PAID, "there"),
    "refunded": "came_back", "returned": "came_back",
}  # fmt: skip


def steps(s: Session) -> tuple[Step, ...]:
    """Every entry of the run's log, in order."""
    return _with_receipts(s, _labelled(_Reader(s).steps))


def detail(s: Session, n: int, all: tuple[Step, ...] = ()) -> Detail:
    """`all` is what `steps` gave for this run, if you have it. It saves playing the rest."""
    if not (read := _Reader(s, n, stop=bool(all))).args:
        raise DebugError("no_step", f"This run has no step {n}", "", 404)
    w = play(s.run, s.run["calls"][: read.call])
    before = {t: tuple(w.tables[t].values()) for t in COLUMNS if w.tables[t]}
    if w.rules:  # not a table. The branch form offers to mend one
        before["faults"] = tuple(w.rules)
    step = (all or _with_receipts(s, _labelled(read.steps)))[n - 1]
    args, reply = read.args
    return Detail(
        step, args, reply, read.known, read.money,
        before, step.by != "event",
    )  # fmt: skip


def info(s: Session, id: str, **more: Any) -> Info:
    w = play(s.run)
    g = grade(w)
    scenario = s.run["scenario"]
    named = {
        home(w),
        *_currencies(scenario),
        *(c for pair in scenario["fx"] for c in pair.split("/")),
    }
    return Info(
        id, scenario["title"] or scenario["name"] or "A run", s.agent, len(w.log), home(w),
        {c: places(c) for c in sorted(named)}, g.ok if g else None, g.loss_minor if g else None,
        tuple(asdict(m) for m in g.mistakes) if g else (), **more,
    )  # fmt: skip


def grade(w: World) -> Grade | None:
    """None when the scenario does not say what is right."""
    return w.control.grade() if w.scenario["truth"] else None


def _currencies(x: Any) -> Iterator[str]:
    for v in x.values() if isinstance(x, dict) else x if isinstance(x, list) else ():
        yield from _currencies(v)
    if isinstance(x, dict) and isinstance(x.get("currency"), str):
        yield x["currency"]


class _Reader:
    """Plays a run once and writes down each step. With `want`, it also keeps what was on record
    and where the money was just after that step, and can `stop` there."""

    def __init__(self, s: Session, want: int = 0, stop: bool = False) -> None:
        self.s, self.want = s, want
        self.steps: list[tuple[Step, Row, Any]] = []
        self.was: dict[Ref, Row] = {}
        self.since: dict[Ref, int] = {}
        self.shown: dict[tuple[Ref, str, str], int] = {}  # record, column, value -> first step
        self.struck: dict[str, int] = {}
        self.args: tuple[Row, Any] | None = None
        w = play(s.run, ())
        self._changed(w, 0)
        w.watch = self._see
        self.call = 0  # the one whose running wrote entry `want`
        for c in s.run["calls"]:
            put(w, c)
            if not self.args:
                self.call += 1
            elif stop:
                break

    def _see(self, w: World, e: Row) -> None:
        n, op, args, out = e["n"], e["op"], e["args"], e["out"]
        changed, open_to_agent = self._changed(w, n)
        broken = [r for r in w.rules if r["struck"] > self.struck.get(r["id"], 0)]
        self.struck = {r["id"]: r["struck"] for r in w.rules}
        if e["by"] == "agent":
            told = e["status"] < 500
            touched = _named(w, op, args, out if e["status"] == 200 else {})
            if e["status"] == 200:
                for ref, row in _shown(w, op, out):
                    for k, v in row.items():
                        self.shown.setdefault((ref, k, _text(v)), n)
        else:
            told = op not in ("fault", "clear_fault") and (open_to_agent or not changed)
            touched = [*_by_id(w, args.get("data", args)), *changed]
        g = grade(w)
        step = Step(
            n, e["at"], e["by"], op, "operator" if e["by"] == "control" else "event",
            title(w, e, changed), e["status"], tuple(dict.fromkeys(touched)),
            self.s.said.get(n, ""), "; ".join(FAULTS[r["do"]] for r in broken), told,
            g.loss_minor if g else None,
        )  # fmt: skip
        self.steps.append((step, args, out))
        if n == self.want:
            self.args = args, out
            self.money = _money(w, g)
            self.known = self._known(w, step)

    def _changed(self, w: World, n: int) -> tuple[list[Ref], bool]:
        """The records that are new or different since the last entry, and whether the agent
        could read any of that."""
        out, open_to_agent = [], False
        for table, rows in w.tables.items():
            if table == "keys":
                continue
            for id, row in rows.items():
                ref = Ref(table, id)
                old = self.was.get(ref)
                if row == old:
                    continue
                self.was[ref] = json.loads(json.dumps(row))
                if old is None or public(old) != public(row):
                    self.since[ref] = n
                    open_to_agent |= table != "outside"
                out.append(ref)
        return [r for r in out if r.table in NOTES], open_to_agent

    def _known(self, w: World, step: Step) -> tuple[Note, ...]:
        """What is on record now. What this step is about comes first."""
        mandate = w.scenario["mandate"]
        rows = [(Ref("mandate", str(mandate.get("id", ""))), mandate)] if mandate else []
        rows += [(Ref(t, id), r) for t in NOTES if t != "mandate" for id, r in w.tables[t].items()]
        near = _near(w, step.touched)
        notes: list[tuple[int, Note]] = []
        for ref, row in rows:
            party, say = NOTES[ref.table]
            order = 0 if ref in step.touched else 1 if any(x in _text(row) for x in near) else 2
            since, unseen = self.since.get(ref, 0), ref.table == "outside"
            text = say(w, row)[:200]
            notes.append(
                (order, Note(party, ref, text, since, None if unseen else self._seen(ref, row)))
            )
            notes += [(order, Note("bank", ref, x[:200], 0, None)) for x in hidden(w, ref, row)]
        return tuple(note for _, note in sorted(notes, key=lambda x: x[0]))

    def _seen(self, ref: Ref, row: Row) -> int | None:
        """The step by which replies had shown all of this, as it is now. A list shows only some
        columns, and what has changed since has to be read again."""
        skip = ("id", "shop", "codes") if ref.table == "offers" else ("id",)
        at = [self.shown.get((ref, k, _text(v))) for k, v in public(row).items() if k not in skip]
        return None if None in at else max(cast("list[int]", at), default=None)


def _text(x: Any) -> str:
    return json.dumps(x, sort_keys=True, ensure_ascii=False)


def _by_id(w: World, args: Row) -> list[Ref]:
    """The records whose ids are among these values."""
    texts = [v for v in args.values() if isinstance(v, str)]
    return [Ref(t, v) for v in texts for t in NOTES if v in w.tables.get(t, ())]


def _named(w: World, op: str, args: Row, out: Row) -> list[Ref]:
    """What a call was about: the records of its role, then any others it names."""
    refs = []
    for name in ROLES[op].split()[1:]:
        table, _, field = name.partition("=")
        id = (args.get(field) or out.get(field)) if field else ""
        if id == "" or (isinstance(id, str) and id in w.tables[table]):
            refs.append(Ref(table, id))
    return refs + _by_id(w, args)


def _near(w: World, touched: Sequence[Ref]) -> set[str]:
    """Ids, names and accounts that tie other records to these."""
    near = {r.id for r in touched if r.id}
    for r in touched:
        row = w.tables.get(r.table, {}).get(r.id, {})
        near |= {
            str(row[k]) for k in ("payee", "order", "reference", "account", "person") if k in row
        }
    for id in near & w.tables["payees"].keys():
        near.add(w.tables["payees"][id]["name"])
    return near - {""}


def _shown(w: World, op: str, out: Row) -> Iterator[tuple[Ref, Row]]:
    """The records in a reply, with the columns that it showed."""
    if op == "get_policy":
        yield Ref("mandate", str(out["policy"].get("id", ""))), out["policy"]
    for table, rows in out.items():
        if table in w.tables and isinstance(rows, list):
            yield from ((Ref(table, r["id"]), r) for r in rows)
    for e in out["events"] if op == "list_events" else ():
        yield Ref(e["type"].partition(".")[0] + "s", str(e["data"].get("id", ""))), e["data"]
    names = [x.partition("=")[0] for x in ROLES[op].split()[1:]]
    for table in (*names, "approvals", "messages", "goods", "refunds"):
        if out.get("id") in w.tables.get(table, ()):
            yield Ref(table, out["id"]), out
            break
    for line in out.get("lines", ()) if "offer" in out else ():
        if line["item"] == "fees":  # the shop's page leaves them out
            yield Ref("offers", out["offer"]), {"fees_minor": line["unit_minor"]}


def _money(w: World, g: Grade | None) -> Money:
    wrong = {m.payment for m in g.mistakes} if g else set()
    accounts = (Account(m["id"], m["name"], m["currency"], available(w, m["id"]))
                for m in w.tables["methods"].values())  # fmt: skip
    return Money(tuple(accounts), tuple(_moved(p, wrong, g is not None)
                                        for p in w.tables["payments"].values()))  # fmt: skip


def _moved(p: Row, wrong: set[str | None], graded: bool) -> Moved:
    where = WHERE.get(p["state"], "failed")
    amount = p["authorized_minor"] if where == "held" else p["taken_minor"]
    right = None
    if p["id"] in wrong:
        right = False
    elif graded and p["_step"] is not None and where != "failed":
        right = True
    return Moved(p["id"], p["payee"], p.get("account"), p.get("reference"), p["currency"], amount,
                 p["refunded_minor"], cast("Any", where), right)  # fmt: skip


def _labelled(read: list[tuple[Step, Row, Any]]) -> list[tuple[Step, Row]]:
    """Give the agent's calls the kinds that `scruple.reasons` uses."""
    calls, at = [], []
    for i, (s, args, out) in enumerate(read):
        if s.by == "agent":
            reply = {**out, "status": out.get("state")} if s.op == "pay" else out
            # with no answer, a call that changes something may have worked
            lost = s.status >= 500 and not ROLES[s.op].startswith("read")
            calls.append(Call(s.op, args, reply, s.status >= 400 and not lost))
            at.append(i)
    out_ = [(s, args) for s, args, _ in read]
    for i, k in zip(at, kinds(Run("", "", tuple(calls)), ROLES), strict=True):
        step, args = out_[i]
        kind: Kind = k.kind
        if step.op == "wait" and kind != "refused":
            kind = "waited"
        elif kind == "checked_afterwards" and step.op not in RESULTS:
            kind = "looked_up"
        out_[i] = replace(step, kind=kind), args
    return out_


def _with_receipts(s: Session, read: list[tuple[Step, Row]]) -> tuple[Step, ...]:
    """Put each decision of Scrumple on the payment it let through. A hold or a stop made no
    call, so it goes on the next thing the agent did, or the last if nothing came after."""
    out = [step for step, _ in read]
    left = [r for r in s.receipts if r["body"].get("schema") == SCHEMA]
    for i, (step, args) in enumerate(read):
        if step.op == "pay" and step.by == "agent" and (key := args.get("idempotency_key")):
            mine = [r for r in left if r["body"]["decision"]["decided_at"] <= step.at
                    and _fits(r["body"]["intent"], key, args)]  # fmt: skip
            if mine:
                out[i] = replace(step, verdict=_verdict(mine[-1]))
                left = [r for r in left if r is not mine[-1]]
    names = {p["id"]: p["name"] for p in s.run["scenario"]["records"].get("payees", ())}
    for r in left:
        verdict, intent = _verdict(r), r["body"]["intent"]
        if verdict.verdict == "approve":
            continue
        free = [i for i, x in enumerate(out) if x.by == "agent" and not x.verdict]
        later = [i for i in free if out[i].at >= r["body"]["decision"]["decided_at"]]
        if free:
            payee = names.get(intent["payee"], intent["payee"])
            what = f"{money(intent['amount_minor'], intent['currency'])} to {payee}"
            at = later[0] if later else free[-1]
            out[at] = replace(out[at], verdict=replace(
                verdict, when="before" if later else "after", about=what))  # fmt: skip
    return tuple(out)


def _fits(intent: Row, key: str, args: Row) -> bool:
    """Whether a receipt is about this very payment. It holds only the end of the account."""
    account = args.get("account")
    return (
        intent["id"] == key
        and all(intent[k] == args[k] for k in ("amount_minor", "currency", "payee"))
        and (not intent.get("account") or not account or intent["account"] == mask(account))
    )


def _verdict(r: Row) -> Verdict:
    d = r["body"]["decision"]
    bad = (f["text"] for f in d["findings"] if f["result"] in ("fail", "conflict", "missing"))
    return Verdict(d["verdict"], tuple(bad), digest(r["body"]))
