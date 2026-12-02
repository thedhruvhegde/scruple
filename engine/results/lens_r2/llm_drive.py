"""Lens R2 part C driver: real models (Groq) through Lens sessions, resumably.

    uv run python results/lens_r2/llm_drive.py MODEL PLAN_JSON [--deadline UNIX_TS]
        [--budget TOKENS] [--max-ablation N]

PLAN_JSON is a list of cells `{"env", "regime", "seed"}` played in order. Each cell
writes `results/lens_r2/llm/<model>/<env>.<regime>.<seed>.json` (the recording, the
Lens analysis with replay and budgeted evidence ablation, token usage). Responses
are cached in `results/lens_r2/llm_cache/` by prompt hash, so a re-run (or an
ablation re-run) replays cached turns for free; a cell whose quota ran out part way
is simply played again later and resumes from the cache. Every network request is
logged (status, tokens; no bodies, no headers) in `results/lens_r2/llm/requests.jsonl`.
Stops cleanly at the model's daily budget or past `--deadline`.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import sys
import time
from pathlib import Path
from typing import Any

from scruple.agents.errors import EpisodeError
from scruple.lens.analyze import analyze
from scruple.lens.envs import adapter
from scruple.lens.futures import case_type, presentation
from scruple.lens.llm import GroqChat, PayloadTooLargeError, QuotaExhaustedError, llm_agent
from scruple.lens.session import LensAgent, LensSession, run_agent

ROOT = Path(__file__).parent
SALT = "lens-r2-llm"


def slug(model: str) -> str:
    return model.replace("/", "__")


def out_path(model: str, cell: dict[str, Any]) -> Path:
    return ROOT / "llm" / slug(model) / f"{cell['env']}.{cell['regime']}.{cell['seed']}.json"


def log(model: str, **kw: Any) -> None:
    p = ROOT / "llm" / slug(model) / "driver.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a") as fh:
        fh.write(json.dumps({"t": round(time.time()), **kw}, default=str) + "\n")
    print(json.dumps(kw, default=str), flush=True)


def guarded(agent: LensAgent) -> LensAgent:
    """413 ends the episode (recorded, never retried); a spent quota propagates."""

    def run(s: LensSession) -> None:
        try:
            agent(s)
        except PayloadTooLargeError as exc:
            s.marks.setdefault("llm", {})["stop"] = f"http_413: {exc}"

    return run


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("model")
    ap.add_argument("plan")
    ap.add_argument("--deadline", type=float, default=None)
    ap.add_argument("--budget", type=int, default=190_000)
    ap.add_argument("--max-ablation", type=int, default=3)
    ap.add_argument("--offline", action="store_true", help="cache only (re-analysis)")
    a = ap.parse_args()
    chat = GroqChat(
        cache_dir=ROOT / "llm_cache",
        daily_budget=a.budget,
        ledger=ROOT / "llm" / "requests.jsonl",
        offline=a.offline,
    )
    cells = json.loads(Path(a.plan).read_text())
    for cell in cells:
        p = out_path(a.model, cell)
        if p.exists() and not a.offline:
            continue
        if a.deadline and time.time() > a.deadline:
            log(a.model, event="deadline_stop", cell=cell)
            return 0
        env, regime, seed = cell["env"], cell["regime"], int(cell["seed"])
        ad = adapter(env)
        ct = case_type(env, regime, seed)
        probe = ad.new_episode(seed, SALT, ct)
        pres = presentation(env, regime, seed, probe)

        def factory(env: str = env) -> LensAgent:
            return guarded(llm_agent(chat, a.model, env))

        before = chat.spent_today(a.model)
        t0 = time.time()
        try:
            s = run_agent(
                ad, factory(), seed, salt=SALT, case_type=ct, presentation=pres, name=a.model
            )
        except QuotaExhaustedError as exc:
            log(a.model, event="quota_stop", cell=cell, detail=str(exc))
            return 0
        rec = s.recording()
        played = chat.spent_today(a.model) - before
        ablation_note = "done"
        try:
            an = analyze(
                ad,
                rec,
                agent=factory,
                replay=True,
                ablation=True,
                max_ablation_evidence=a.max_ablation,
                ablation_modes=("remove",),
            )
        except QuotaExhaustedError as exc:
            ablation_note = f"pending (quota): {exc}"
            an = analyze(ad, rec, agent=None, replay=True, ablation=False)
        except EpisodeError as exc:
            ablation_note = f"failed: {exc}"
            an = analyze(ad, rec, agent=None, replay=True, ablation=False)
        total = chat.spent_today(a.model) - before
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps(
                {
                    "cell": cell,
                    "model": a.model,
                    "salt": SALT,
                    "case_type": ct,
                    "tokens_episode": played,
                    "tokens_with_ablation": total,
                    "seconds": round(time.time() - t0),
                    "ablation": ablation_note,
                    "recording": rec.model_dump(mode="json"),
                    "analysis": an.model_dump(mode="json"),
                }
            )
        )
        log(
            a.model,
            event="cell_done",
            cell=cell,
            tokens=[played, total],
            value=rec.value_minor,
            regret=an.episode_regret_minor,
            findings=sorted({f.signature for f in an.findings}),
            stop=rec.meta.get("marks", {}).get("llm", {}).get("stop"),
            ablation=ablation_note,
        )
        if ablation_note.startswith("pending"):
            with contextlib.suppress(OSError):
                p.unlink()  # re-done (from the cache) when quota returns
            return 0
    log(a.model, event="plan_done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
