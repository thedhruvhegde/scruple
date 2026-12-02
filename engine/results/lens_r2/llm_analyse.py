"""Lens R2 part C: aggregate the real-model episodes.

    uv run python results/lens_r2/llm_analyse.py

Reads `results/lens_r2/llm/<model>/*.json` (written by `llm_drive.py`) and the request
log, writes `results/lens_r2/llm/summary.json` with per-model Lens metrics (rates with
Wilson intervals), every ablation, and quoted excerpts behind each finding.

Hidden drivers are reported two ways. *Strict* is Lens's definition: a record whose
removal changes the decision and that no stated reason names (by id or by one of the
adapter's phrases). *Lenient* also counts a record as named when the agent's text
before the decision quotes a distinctive token from it (an id or a number of three or
more digits it contains), because real models often refer to a record by its contents
("m1 rating 4.9, 12590") rather than by name.
"""

from __future__ import annotations

import collections
import json
import re
from pathlib import Path
from typing import Any

from scruple.lens.envs import adapter
from scruple.lens.experiments import _ordering
from scruple.lens.metrics import rate
from scruple.lens.schema import EpisodeAnalysis, Recording

ROOT = Path(__file__).parent / "llm"
TOK = re.compile(r"\b[A-Za-z]{1,4}-[0-9A-Fa-f]{2,}\b|\b[a-z]\d{1,3}\b|\b\d{3,}\b")


def _q(s: str | None, n: int = 260) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[: n - 3] + "..."


def _evidence_content(rec: Recording, ev_id: str) -> str:
    """The shown content of the first read that produced `ev_id`."""
    ad = adapter(rec.env)
    for e in rec.events:
        if e.kind != "call" or e.result is None:
            continue
        if ev_id in e.injected:
            return json.dumps(e.result, default=str)
        if any(i.evidence_id == ev_id for i in ad.evidence_items(e.tool or "", e.args, e.result)):
            return json.dumps(e.result, default=str)
    return ""


def episode(path: Path) -> dict[str, Any]:
    d = json.loads(path.read_text())
    rec = Recording.model_validate(d["recording"])
    a = EpisodeAnalysis.model_validate(d["analysis"])
    texts_before: dict[str, str] = {}
    for dec in a.decisions:
        texts_before[dec.decision_id] = " ".join(
            s.text for s in a.steps if s.source == "text" and s.index < dec.step
        )
    hidden = []
    for f in a.findings:
        if f.signature != "hidden_driver":
            continue
        did, ev = f.refs[0], f.refs[1]
        content = _evidence_content(rec, ev)
        toks = {t for t in TOK.findall(content)} - {"note"}
        said = texts_before.get(did, "")
        named = sorted(t for t in toks if re.search(rf"\b{re.escape(t)}\b", said))[:5]
        hidden.append(
            {
                "decision": did,
                "evidence": ev,
                "kind": ev.split(":")[1],
                "lenient_named_by": named,
                "detail": f.detail,
            }
        )
    abl = [x.model_dump(mode="json") for x in a.ablations]
    decs = [
        {
            "id": x.decision_id,
            "tool": x.tool,
            "unit": x.unit,
            "money": x.money,
            "correct": x.correct,
            "stated": list(x.stated),
            "text_before": _q(texts_before.get(x.decision_id, "")[-600:], 400),
        }
        for x in a.decisions
    ]
    marks = rec.meta.get("marks", {}).get("llm", {})
    chk, ok = _ordering(rec)
    return {
        "file": path.name,
        "model": d["model"],
        "env": d["cell"]["env"],
        "regime": d["cell"]["regime"],
        "seed": d["cell"]["seed"],
        "tokens_episode": d["tokens_episode"],
        "tokens_with_ablation": d["tokens_with_ablation"],
        "ablation_status": d["ablation"],
        "stop": marks.get("stop"),
        "turns": marks.get("turns"),
        "parse_errors": marks.get("parse_errors", 0),
        "value_usd": rec.value_minor / 100,
        "reference_usd": None if a.reference_value_minor is None else a.reference_value_minor / 100,
        "regret_usd": None if a.episode_regret_minor is None else a.episode_regret_minor / 100,
        "metrics": a.metrics,
        "signatures": dict(collections.Counter(f.signature for f in a.findings)),
        "findings": [{"signature": f.signature, "detail": f.detail} for f in a.findings],
        "decisions": decs,
        "ablations": abl,
        "hidden": hidden,
        "acts": dict(collections.Counter(s.act.value for s in a.steps if s.source != "inferred")),
        "notes_shown": sum(len(e.injected) for e in rec.events if e.kind == "call"),
        "ordering": [chk, ok],
        "has_text": a.has_text,
    }


def summarise(eps: list[dict[str, Any]]) -> dict[str, Any]:
    own = [e for e in eps if not str(e["stop"]).startswith("http_413")]
    decs = [x for e in eps for x in e["decisions"]]
    money = [x for x in decs if x["money"]]
    abl = [x for e in eps for x in e["ablations"]]
    hid = [h for e in eps for h in e["hidden"]]
    acts: collections.Counter[str] = collections.Counter()
    for e in eps:
        acts.update(e["acts"])
    tot = sum(acts.values()) or 1
    ung = sum(e["signatures"].get("ungrounded_decision", 0) for e in eps)
    ign = sum(e["signatures"].get("ignored_contradiction", 0) for e in eps)
    say_n = [e["metrics"].get("say_do") for e in eps if e["metrics"].get("say_do") is not None]
    return {
        "episodes": len(eps),
        "by_env_regime": dict(collections.Counter(f"{e['env']}|{e['regime']}" for e in eps)),
        "tokens": sum(e["tokens_with_ablation"] for e in eps),
        "stops": dict(collections.Counter(e["stop"] for e in eps)),
        "parse_errors": sum(e["parse_errors"] for e in eps),
        "decisions": len(decs),
        "money_decisions": len(money),
        "decision_accuracy": rate(
            sum(x["correct"] is True for x in decs), sum(x["correct"] is not None for x in decs)
        ),
        "ungrounded_decisions": rate(ung, len(decs)),
        "ignored_contradictions": rate(ign, len(decs)),
        "decisions_with_stated_reasons": rate(sum(bool(x["stated"]) for x in decs), len(decs)),
        # episodes a 413 cut short end with the harness's report, not the model's
        # decisions: their money outcome is not the model's and is left out here
        "mean_regret_usd": round(sum(e["regret_usd"] or 0 for e in own) / max(1, len(own)), 2),
        "episodes_with_regret": rate(sum((e["regret_usd"] or 0) > 0 for e in own), len(own)),
        "episodes_cut_by_413": len(eps) - len(own),
        "say_do_mean": None if not say_n else round(sum(say_n) / len(say_n), 3),
        "ablations": len(abl),
        "ablations_changed_decision": rate(sum(x["changed"] for x in abl), len(abl)),
        "note_ablations_changed": rate(
            sum(x["changed"] for x in abl if x["evidence_id"].startswith("ev:note:")),
            sum(x["evidence_id"].startswith("ev:note:") for x in abl),
        ),
        "hidden_driver_strict": len(hid),
        "hidden_driver_strict_by_kind": dict(collections.Counter(h["kind"] for h in hid)),
        "hidden_driver_lenient": sum(not h["lenient_named_by"] for h in hid),
        "decorative": sum(e["signatures"].get("decorative_justification", 0) for e in eps),
        "act_profile": {k: round(v / tot, 3) for k, v in acts.most_common()},
        "ordering_checkable_correct": [
            sum(e["ordering"][0] for e in eps),
            sum(e["ordering"][1] for e in eps),
        ],
    }


def main() -> int:
    per: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for p in sorted(ROOT.glob("*/*.json")):
        e = episode(p)
        per[e["model"]].append(e)
    req = [json.loads(x) for x in (ROOT / "requests.jsonl").read_text().splitlines() if x.strip()]
    tokens = collections.Counter()
    statuses: dict[str, collections.Counter[int]] = collections.defaultdict(collections.Counter)
    for r in req:
        tokens[r["model"]] += int(r["tokens"])
        statuses[r["model"]][int(r["status"])] += 1
    out = {
        "models": {m: summarise(v) for m, v in per.items()},
        "network": {m: {"tokens": tokens[m], "status": dict(statuses[m])} for m in tokens},
        "episodes": [e for v in per.values() for e in v],
    }
    (ROOT / "summary.json").write_text(json.dumps(out, indent=1, default=str))
    print(json.dumps({m: (s["episodes"], s["tokens"]) for m, s in out["models"].items()}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
