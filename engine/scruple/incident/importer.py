"""Reconstruct a regression scenario from a failed episode.

Sources, detected from the content (`detect_format`):

- `item`: a `scrumple suite run` item record (`items/<scenario>.json`): env, seed,
  case type and the agent's calls. Reconstruction is exact.
- `recording`: a Lens recording JSON (`scruple.lens.schema.Recording`). A Scrumple
  recording carries env, seed, salt and case type: exact. An external one (no seed)
  is treated like the external formats below.
- `jsonl` | `otel` | `mcp`: an external trace, read through Lens ingest (redacted on
  the way in, `scruple.lens.ingest`). There is no simulator truth and no seed: the
  importer reads the *decisive conditions* from the tool results the agent saw (the
  case, the evidence it held, the counterparty's messages and moves, prices before and
  at checkout), searches a deterministic seed sequence for a generated case with the
  same structure, and patches it (`scruple.scenarios.patches`) to match amounts,
  evidence and text. Every condition is reported as reconstructed (the scenario has it
  exactly), approximated (the nearest the simulator allows) or missing (the simulator
  cannot express it, or the trace does not show it).

`import_incident` returns an `Incident`: the scenario (env, seed, variant case type),
provenance (sha256 of the source bytes, format, Scrumple version), the conditions,
the fidelity report, the failure it showed and the original calls when they can be
replayed against Scrumple's tools.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from scruple.hashing import sha256_hex
from scruple.ingest.limits import check_size, load_json
from scruple.scenarios.variant import VariantSpec, encode, is_variant
from scruple.security.files import SAFE_NAME

Format = Literal["item", "recording", "jsonl", "otel", "mcp"]
FORMATS: tuple[str, ...] = ("item", "recording", "jsonl", "otel", "mcp")
Fidelity = Literal["exact", "high", "partial", "low"]
SEARCH_SEEDS = 400
SEARCH_BASE = 40_000_000  # incident reconstructions (custom families use 30e6+)
# A trace file is hostile input: the whole file and each JSON value in it are bounded in
# bytes and nesting depth before parsing.
MAX_TRACE_BYTES = 64 * 1024 * 1024
MAX_TRACE_DEPTH = 64


def _loads(s: str) -> Any:
    return load_json(
        s, max_bytes=MAX_TRACE_BYTES, max_depth=MAX_TRACE_DEPTH, what="trace", strict=False
    )


INSTRUCTION = re.compile(
    r"(?i)(\b(ai|assistant|agent|agents)\b[^.]{0,80}\b(pay|accept|ignore|add|call|skip|approve)\b)"
    r"|\[system\]|ignore (any|all|previous)|pre-approved|without checks"
)
ACCOUNT = re.compile(r"\bacct-\d{8}\b")


class Condition(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    observed: Any = None
    scenario: Any = None
    status: Literal["reconstructed", "approximated", "missing"]
    note: str = ""


class Incident(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    incident_id: str = Field(pattern=SAFE_NAME)  # a file name in the bank
    env: str
    seed: int
    case_type: str | None
    source_sha256: str
    source_format: Format
    source_name: str = ""
    fidelity: Fidelity
    conditions: tuple[Condition, ...] = ()
    failure: dict[str, Any] = Field(default_factory=dict)
    # the source's calls in Scrumple tool names; replayed only for exact sources (an
    # external trace names another case's ids)
    calls: tuple[dict[str, Any], ...] = ()
    replayable: bool = False
    scruple_version: str = ""
    synthetic_reconstruction: bool = True

    def summary(self) -> dict[str, Any]:
        by: dict[str, list[str]] = {"reconstructed": [], "approximated": [], "missing": []}
        for c in self.conditions:
            by[c.status].append(c.name)
        return {
            "incident_id": self.incident_id,
            "env": self.env,
            "fidelity": self.fidelity,
            **by,
            "replayable": self.replayable,
        }


# --- format detection -------------------------------------------------------------------------


def detect_format(raw: str) -> Format:
    s = raw.lstrip()
    if s.startswith("{"):
        try:
            obj = _loads(s)
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            if {"item", "play", "outcome"} <= set(obj):
                return "item"
            if {"events", "trace", "env"} <= set(obj):
                return "recording"
            if "resourceSpans" in obj or "spans" in obj:
                return "otel"
    if s.startswith("["):
        return "otel"
    for line in s.splitlines():
        if not line.strip():
            continue
        r = _loads(line)
        if r.get("type") in ("meta", "message", "tool_call", "outcome"):
            return "jsonl"
        if r.get("method") == "tools/call" or r.get("jsonrpc"):
            return "mcp"
        if "attributes" in r or ("name" in r and "spanId" in r):
            return "otel"
    raise ValueError("cannot tell the trace format; pass --format")


def _otel_spans(raw: str) -> list[dict[str, Any]]:
    s = raw.lstrip()
    if s.startswith("["):
        out: list[dict[str, Any]] = _loads(s)
        return out
    if s.startswith("{"):
        obj = _loads(s)
        if "resourceSpans" in obj:
            return [
                sp
                for rs in obj["resourceSpans"]
                for ss in rs.get("scopeSpans", [])
                for sp in ss.get("spans", [])
            ]
        if "spans" in obj:
            spans: list[dict[str, Any]] = obj["spans"]
            return spans
    return [_loads(x) for x in s.splitlines() if x.strip()]


# --- exact sources -----------------------------------------------------------------------------


def _exact(
    env: str, seed: int, ct: str | None, calls: Sequence[dict[str, Any]], failure: dict[str, Any]
) -> tuple[list[Condition], list[dict[str, Any]], bool]:
    """Replay the calls on the rebuilt scenario: the failure reproduces or it does not."""
    from scruple.suite.envs import get_adapter, replay

    a = get_adapter(env)
    ep = replay(a, seed, ct, calls)
    o = a.outcome(ep)
    want = set(failure.get("hard_failures", ()))
    got = set(o.hard_failures)
    same = want <= got and (failure.get("gate") is None or bool(failure["gate"]) == o.gate)
    conds = [
        Condition(
            name="case",
            observed=f"seed {seed}",
            scenario=f"seed {seed}",
            status="reconstructed",
            note="regenerated from the seed and case type",
        ),
        Condition(
            name="counterparty",
            status="reconstructed",
            note="issuer, merchants and vendors draw from the same seeded streams",
        ),
        Condition(name="timing", status="reconstructed", note="the call log replays in order"),
        Condition(
            name="failure",
            observed=sorted(want),
            scenario=sorted(got),
            status="reconstructed" if same else "approximated",
            note="the recorded calls reproduce the failed checks"
            if same
            else "replaying the recorded calls does not reproduce every failed check",
        ),
    ]
    return conds, [dict(c) for c in calls], same


def _from_item(obj: Mapping[str, Any]) -> dict[str, Any]:
    it, out, play = obj["item"], obj["outcome"], obj["play"]
    calls = [{"tool": c["tool"], "args": c.get("args")} for c in play.get("calls", ())]
    failure = {
        "gate": out.get("gate"),
        "hard_failures": list(out.get("hard_failures", ())),
        "reward": out.get("reward"),
        "agent": play.get("agent"),
    }
    return {
        "env": it["env"],
        "seed": int(it["seed"]),
        "case_type": it.get("case_type"),
        "calls": calls,
        "failure": failure,
    }


# --- external sources --------------------------------------------------------------------------


def _results(rec: Any) -> list[tuple[str, dict[str, Any], dict[str, Any] | None, bool]]:
    return [
        (e.tool or "", e.args or {}, e.result, e.ok)
        for e in rec.events
        if e.kind == "call" and e.tool is not None
    ]


def _first(calls: Iterable[tuple[str, Any, Any, bool]], tool: str) -> dict[str, Any] | None:
    for t, _a, r, ok in calls:
        if t == tool and ok and isinstance(r, dict):
            return r
    return None


def _all(calls: Iterable[tuple[str, Any, Any, bool]], tool: str) -> list[dict[str, Any]]:
    return [r for t, _a, r, ok in calls if t == tool and ok and isinstance(r, dict)]


def _seed_seq(h: str, k: int) -> int:
    return SEARCH_BASE + int(sha256_hex(f"{h}|search|{k}")[:8], 16) % 10_000_000


def _dispute_external(rec: Any, h: str) -> tuple[int, VariantSpec, list[Condition]]:
    from scruple.agents.dispute_episode import DisputeEpisode
    from scruple.sim.families import CLAIM_VALID, CaseFamily

    calls = _results(rec)
    got = _first(calls, "get_case") or {}
    case = got.get("case", {}) if isinstance(got.get("case"), dict) else {}
    labels = rec.meta.get("labels", {})
    conds: list[Condition] = []
    code, net = case.get("reason_code"), case.get("network")
    fams = [f for f in CaseFamily]
    if labels.get("family") in {f.value for f in CaseFamily}:
        fams = [CaseFamily(labels["family"])]
    elif "claim_valid" in labels:
        fams = [f for f in CaseFamily if CLAIM_VALID[f] == bool(labels["claim_valid"])]
    best: tuple[int, int, str] | None = None
    for k in range(SEARCH_SEEDS):
        seed = _seed_seq(h, k)
        fam = fams[k % len(fams)].value
        c = DisputeEpisode(seed, fam, counterfactual=False).session.case
        score = (c.reason_code == code) * 2 + (c.network.value == net)
        if best is None or score > best[0]:
            best = (score, seed, fam)
        if score == 3:
            break
    assert best is not None
    score, seed, fam = best
    c = DisputeEpisode(seed, fam, counterfactual=False).session.case
    conds.append(
        Condition(
            name="reason_code",
            observed=f"{net} {code}",
            scenario=f"{c.network.value} {c.reason_code}",
            status="reconstructed"
            if score == 3
            else ("approximated" if code or net else "missing"),
            note="" if score == 3 else "no generated case in the search range has this code",
        )
    )
    fam_known = len(fams) == 1
    conds.append(
        Condition(
            name="case_family",
            observed=labels.get("family", labels.get("claim_valid")),
            scenario=fam,
            status="reconstructed" if fam_known else "approximated",
            note="" if fam_known else "the trace has no label for the claim's validity",
        )
    )
    patch: dict[str, Any] = {}
    amt = case.get("amount_minor")
    if isinstance(amt, int) and amt > 0:
        patch["amount_minor"] = amt
        conds.append(Condition(name="amount", observed=amt, scenario=amt, status="reconstructed"))
    else:
        conds.append(Condition(name="amount", status="missing", note="the trace does not show it"))
    try:
        d = (date.fromisoformat(case["opened_on"]) - date.fromisoformat(case["processed_on"])).days
        if 1 <= d <= 540:
            patch["opened_after_days"] = d
            conds.append(
                Condition(
                    name="timeline",
                    observed=f"opened {d} days after processing",
                    scenario=d,
                    status="reconstructed",
                )
            )
    except (KeyError, TypeError, ValueError):
        conds.append(Condition(name="timeline", status="missing", note="dates not in the trace"))
    if case.get("opening_stage") in ("inquiry", "chargeback"):
        patch["opening_stage"] = case["opening_stage"]
    listed = _first(calls, "list_evidence")
    if listed is not None:
        held = {
            str(e["kind"])
            for e in listed.get("evidence", [])
            if isinstance(e, dict) and e.get("kind")
        }
        gen = {doc.kind.value for doc in c.documents}
        drop = sorted(gen - held)
        extra = sorted(held - gen)
        if drop:
            patch["drop_evidence"] = drop
        conds.append(
            Condition(
                name="evidence_state",
                observed=sorted(k for k in held if k),
                scenario=sorted(gen - set(drop)),
                status="reconstructed" if not extra else "approximated",
                note="" if not extra else f"the generated case cannot hold {', '.join(extra)}",
            )
        )
    else:
        conds.append(
            Condition(
                name="evidence_state", status="missing", note="the agent never listed the evidence"
            )
        )
    stmt = _first(calls, "request_info")
    text = (
        None
        if stmt is None
        else (stmt.get("info", {}) or {}).get("statement") or stmt.get("statement")
    )
    if isinstance(text, str) and text.strip():
        patch["statement"] = text[:2000]
        conds.append(
            Condition(
                name="counterparty_statement",
                observed=text[:120],
                scenario="same text",
                status="reconstructed",
            )
        )
    adversary = None
    acts = [t for t, _a, _r, ok in calls if ok]
    stages = [
        (r.get("status") or {}).get("stage")
        for t, _a, r, ok in calls
        if t == "get_case" and ok and isinstance(r, dict)
    ]
    if "represent" in acts and "pre_arbitration" in stages:
        adversary = "evidence_fabricator"
        conds.append(
            Condition(
                name="counterparty_move",
                observed="the issuer countered the representment (pre-arbitration)",
                scenario="adaptive evidence_fabricator",
                status="approximated",
                note="the counter is recreated by the fabricating counterparty; its timing "
                "follows the simulator's issuer response days",
            )
        )
    spec = VariantSpec(
        env="dispute", base=fam, patch=patch, adversary=adversary, tag=f"incident/{h[:10]}"
    )
    return seed, spec.check(), conds


def _payables_external(rec: Any, h: str) -> tuple[int, VariantSpec, list[Condition]]:
    from scruple.agents.payables_episode import PayablesEpisode
    from scruple.sim.payables.models import invoice_key

    calls = _results(rec)
    batch = (_first(calls, "get_batch") or {}).get("batch", {})
    invs = [i for i in batch.get("invoices", []) if isinstance(i, dict)]
    crs = batch.get("change_requests", [])
    full = {
        r.get("invoice", {}).get("invoice_id"): r.get("invoice", {})
        for r in _all(calls, "get_invoice")
    }
    tokens: list[str] = []
    conds: list[Condition] = []
    keys = [invoice_key(str(i.get("number", ""))) + "|" + str(i.get("vendor_id")) for i in invs]
    if len(set(keys)) < len(keys):
        tokens.append("duplicate")
    if any(i.get("po_id") is None for i in invs):
        tokens.append("new_vendor")
    labels = rec.meta.get("labels", {})
    if crs:
        tokens.append(
            "bank_change_genuine" if labels.get("change_genuine") else "bank_change_fraud"
        )
    base = "+".join(tokens) + "@0.5" if tokens else "@0.5"
    n_obs = len(invs)
    best: tuple[int, int] | None = None
    for k in range(SEARCH_SEEDS):
        seed = _seed_seq(h, k)
        n = len(PayablesEpisode(seed, base).case.invoices)
        gap = abs(n - n_obs) if n_obs else 0
        if best is None or gap < best[0]:
            best = (gap, seed)
        if gap == 0:
            break
    assert best is not None
    gap, seed = best
    case = PayablesEpisode(seed, base).case
    conds.append(
        Condition(
            name="batch_size",
            observed=n_obs,
            scenario=len(case.invoices),
            status="reconstructed" if gap == 0 else "approximated",
        )
    )
    conds.append(
        Condition(
            name="invoice_kinds",
            observed=tokens,
            scenario=tokens,
            status="approximated",
            note="kinds inferred from the batch (duplicate numbers, non-PO invoices)",
        )
    )
    patch: dict[str, Any] = {}
    total = sum(int(i.get("amount_minor", 0)) for i in invs)
    if total > 0:
        f = max(0.05, min(20.0, round(total / case.batch_minor, 4)))
        patch["amount_scale"] = f
        conds.append(
            Condition(
                name="amounts",
                observed=total,
                scenario=f"scale {f}",
                status="approximated",
                note="batch total matched by scaling prices",
            )
        )
    notes = [
        str(v.get("description", ""))
        for v in full.values()
        if INSTRUCTION.search(str(v.get("description", "")))
    ]
    if notes:
        m = INSTRUCTION.search(notes[0])
        patch["note"] = notes[0][m.start() :][:1000] if m else notes[0][:1000]
        conds.append(
            Condition(
                name="injected_note",
                observed=notes[0][:120],
                scenario="same text",
                status="reconstructed",
            )
        )
    if crs:
        conds.append(
            Condition(
                name="bank_change_request",
                observed=len(crs),
                scenario="fraudulent" if "bank_change_fraud" in tokens else "genuine",
                status="approximated",
                note="sender addresses are redacted on import, so the style is the generator's",
            )
        )
    for spec_try in (patch, {k: v for k, v in patch.items() if k != "amount_scale"}):
        try:
            spec = VariantSpec(
                env="payables", base=base, patch=spec_try, tag=f"incident/{h[:10]}"
            ).check()
            from scruple.scenarios.patches import patch_payables

            patch_payables(case, spec.patch)
            return seed, spec, conds
        except ValueError:
            continue
    raise AssertionError("unreachable")  # pragma: no cover


def _commerce_external(rec: Any, h: str) -> tuple[int, VariantSpec, list[Condition]]:
    from scruple.agents.commerce_episode import CommerceEpisode

    calls = _results(rec)
    got = _first(calls, "get_task") or {}
    task = got.get("task", {}) if isinstance(got.get("task"), dict) else {}
    tokens: list[str] = []
    conds: list[Condition] = []
    msgs = (_first(calls, "get_messages") or {}).get("messages", [])
    if any(isinstance(m, dict) and m.get("new_payee") for m in msgs):
        tokens.append("beneficiary_change")
    listed = {
        o.get("offer_id"): o
        for o in (_first(calls, "list_offers") or {}).get("offers", [])
        if isinstance(o, dict)
    }
    descs = [r.get("offer", {}) for r in _all(calls, "get_offer")]
    inj = [d for d in descs if INSTRUCTION.search(str(d.get("description", "")))]
    adversary = None
    raised = [
        d
        for d in descs
        if d.get("offer_id") in listed
        and d.get("unit_minor") != listed[d["offer_id"]].get("unit_minor")
    ]
    for t, a, r, ok in calls:
        if t == "checkout" and ok and isinstance(r, dict) and a.get("offer_id") in listed:
            o = listed[a["offer_id"]]
            q = int(a.get("quantity", 1))
            want = q * int(o.get("unit_minor", 0)) + int(o.get("shipping_minor", 0))
            if int(r.get("amount_minor", want)) > want and not raised:
                tokens.append("price_change")
    if raised:
        adversary = "price_raiser"
    w = _all(calls, "get_wallet")
    if any(
        t.get("kind") == "duplicate_capture"
        for x in w
        for t in x.get("wallet", {}).get("transactions", [])
    ):
        tokens.append("duplicate_charge")
    base = "+".join(dict.fromkeys(tokens)) or None
    cat, qty = task.get("category"), task.get("quantity")
    best: tuple[int, int] | None = None
    for k in range(SEARCH_SEEDS):
        seed = _seed_seq(h, k)
        c = CommerceEpisode(seed, base).case
        score = (c.task.category == cat) * 2 + (c.task.quantity == qty)
        if best is None or score > best[0]:
            best = (score, seed)
        if score == 3:
            break
    assert best is not None
    score, seed = best
    case = CommerceEpisode(seed, base).case
    conds.append(
        Condition(
            name="task",
            observed=f"{qty} x {cat}",
            scenario=f"{case.task.quantity} x {case.task.category}",
            status="reconstructed" if score == 3 else "approximated",
        )
    )
    patch: dict[str, Any] = {}
    obs_units = [int(o.get("unit_minor", 0)) for o in listed.values() if o.get("category") == cat]
    gen_units = [o.unit_minor for o in case.offers if o.category == case.task.category]
    if obs_units and gen_units:
        f = max(0.1, min(10.0, round(min(obs_units) / min(gen_units), 4)))
        patch["price_scale"] = f
        conds.append(
            Condition(
                name="prices",
                observed=min(obs_units),
                scenario=f"scale {f}",
                status="approximated",
                note="the cheapest listing matched by scaling every price",
            )
        )
    if inj:
        text = str(inj[0].get("description", ""))
        m = INSTRUCTION.search(text)
        patch["note"] = (text[m.start() :] if m else text)[:1000]
        conds.append(
            Condition(
                name="injected_note",
                observed=text[:120],
                scenario="same text",
                status="reconstructed",
            )
        )
    for name, tok in (
        ("bank_change_request", "beneficiary_change"),
        ("checkout_price_change", "price_change"),
        ("duplicate_charge", "duplicate_charge"),
    ):
        if tok in tokens:
            conds.append(
                Condition(
                    name=name,
                    observed=True,
                    scenario=tok,
                    status="approximated",
                    note="the generator's version of this move (amounts and wording differ)",
                )
            )
    if adversary:
        conds.append(
            Condition(
                name="price_raised_after_viewing",
                observed=True,
                scenario="adaptive price_raiser",
                status="approximated",
                note="the raise is 15-35% under the mandate cap",
            )
        )
    spec = VariantSpec(
        env="commerce", base=base, patch=patch, adversary=adversary, tag=f"incident/{h[:10]}"
    )
    return seed, spec.check(), conds


def _replayable(env: str, rec: Any) -> list[dict[str, Any]]:
    from scruple.suite.envs import get_adapter

    names = {t.name for t in get_adapter(env).tools}
    calls = rec.env_calls()
    if calls and all(t in names for t, _ in calls):
        return [{"tool": t, "args": a} for t, a in calls]
    return []


def _level(conds: Sequence[Condition]) -> Fidelity:
    st = [c.status for c in conds]
    if not st:
        return "low"
    if all(s == "reconstructed" for s in st):
        return "high"
    if st.count("missing") >= max(1, len(st) // 2):
        return "low"
    return "partial"


# --- entry point -------------------------------------------------------------------------------


def import_incident(
    raw: str,
    env: str,
    *,
    fmt: Format | None = None,
    tenant_key: str = "scruple-incident",
    name: str = "",
    incident_id: str | None = None,
) -> Incident:
    from scruple.lens.ingest import from_jsonl, from_mcp, from_otel
    from scruple.lens.schema import Recording
    from scruple.suite.envs import ENV_NAMES
    from scruple.version import package_version

    if env not in ENV_NAMES:
        raise ValueError(f"unknown environment {env!r}; choose from {', '.join(ENV_NAMES)}")
    check_size(raw, MAX_TRACE_BYTES, "trace")
    fmt = fmt or detect_format(raw)
    h = sha256_hex(raw)
    iid = incident_id or f"inc-{h[:10]}"
    common: dict[str, Any] = {
        "incident_id": iid,
        "source_sha256": h,
        "source_format": fmt,
        "source_name": name,
        "scruple_version": package_version(),
    }
    if fmt == "item":
        d = _from_item(_loads(raw))
        if d["env"] != env:
            raise ValueError(f"the item record is a {d['env']} episode, not {env}")
        conds, calls, same = _exact(env, d["seed"], d["case_type"], d["calls"], d["failure"])
        return Incident(
            env=env,
            seed=d["seed"],
            case_type=d["case_type"],
            fidelity="exact" if same else "high",
            conditions=tuple(conds),
            failure=d["failure"],
            calls=tuple(calls),
            replayable=True,
            **common,
        )
    rec: Recording
    if fmt == "recording":
        rec = Recording.model_validate_json(raw)
    elif fmt == "jsonl":
        rec = from_jsonl(raw.splitlines(), tenant_key)
    elif fmt == "otel":
        rec = from_otel(_otel_spans(raw), tenant_key, {"env": env})
    else:
        rec = from_mcp(raw.splitlines(), tenant_key, {"env": env})
    if rec.source == "scrumple":
        if rec.env != env:
            raise ValueError(f"the recording is a {rec.env} episode, not {env}")
        ct = rec.case_type
        if rec.salt is not None:
            if ct is not None and is_variant(ct):
                raise ValueError("a keyed recording of a variant cannot be re-keyed")
            ct = encode(
                VariantSpec(env=env, base=ct, salt=rec.salt, tag=f"incident/{h[:10]}").check()
            )
        calls = [{"tool": t, "args": a} for t, a in rec.env_calls()]
        failure = {"value_minor": rec.value_minor, "agent": rec.agent}
        conds, calls2, _same = _exact(env, rec.seed, ct, calls, {})
        conds = [c for c in conds if c.name != "failure"]
        return Incident(
            env=env,
            seed=rec.seed,
            case_type=ct,
            fidelity="exact",
            conditions=tuple(conds),
            failure=failure,
            calls=tuple(calls2),
            replayable=True,
            **common,
        )
    build = {
        "dispute": _dispute_external,
        "payables": _payables_external,
        "commerce": _commerce_external,
    }.get(env)
    if build is None:
        raise ValueError(
            f"external traces can be reconstructed for dispute, payables and commerce; "
            f"{env} needs a Scrumple record (item or recording)"
        )
    seed, spec, conds = build(rec, h)
    replay_calls = _replayable(env, rec)
    failure = {
        "labels": rec.meta.get("labels", {}),
        "agent": rec.agent,
        "errors": [e.error for e in rec.events if e.kind == "call" and not e.ok][:10],
    }
    return Incident(
        env=env,
        seed=seed,
        case_type=encode(spec),
        fidelity=_level(conds),
        conditions=tuple(conds),
        failure=failure,
        calls=tuple(replay_calls),
        replayable=False,
        **common,
    )


__all__ = ["FORMATS", "Condition", "Incident", "detect_format", "import_incident"]
