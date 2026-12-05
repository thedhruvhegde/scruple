"""A fixed corpus of recorded episodes and every registered verifier's grade of each.

The corpus (`data/corpus_<env>.json`) holds, per episode, the environment, seed, case
type, the policy that played it and the agent's calls exactly as recorded, plus the
trace head the replay produced. The goldens (`data/golden_<env>.json`) hold, for every
verifier registered for that environment (`<env>@1` .. `<env>@4`), the gate, the reward
and each check's (passed, score).

Regenerate only after an intended change, then review the diff:

    uv run python -m tests.conformance.verifier_corpus            # goldens only
    uv run python -m tests.conformance.verifier_corpus --corpus   # re-record the corpus too
"""

from __future__ import annotations

import contextlib
import json
import sys
from pathlib import Path
from typing import Any

from scruple.agents.errors import EpisodeError
from scruple.finops.verifiers import VERIFIERS
from scruple.suite.envs import ENV_NAMES
from tests.sweep import _harness as hx

DATA = Path(__file__).parent / "data"
SEEDS = (0, 1, 2, 3)


def corpus_case_types(env: str) -> tuple[str | None, ...]:
    """The default case type and one family (or one curriculum point)."""
    cts = hx.case_types(env)
    return (None, cts[1])


def verifier_ids(env: str) -> list[str]:
    return sorted(v for v in VERIFIERS if v.split("@")[0] == env)


def key_of(e: dict[str, Any]) -> str:
    return f"{e['policy']}|{e['seed']}|{e['case_type'] or 'default'}"


def record_corpus(env: str) -> list[dict[str, Any]]:
    out = []
    for ct in corpus_case_types(env):
        for seed in SEEDS:
            for pol in (*hx.policies(env), "do_nothing"):
                if pol == "oracle":
                    continue  # it reads the truth; its calls do not replay as an agent's
                ep = hx.play(env, pol, seed, ct)
                calls = hx.agent_calls(env, ep)
                out.append(
                    {
                        "env": env,
                        "seed": seed,
                        "case_type": ct,
                        "policy": pol,
                        "calls": [[t, a] for t, a in calls],
                    }
                )
    for e in out:
        e["trace_head"] = str(replay(e).trace.head)
    return out


def replay(e: dict[str, Any]) -> Any:
    ep = hx.make(e["env"], e["seed"], e["case_type"])
    for tool, args in e["calls"]:
        if ep.closed:
            break
        with contextlib.suppress(EpisodeError):
            ep.call(tool, args)
    if not ep.closed:
        ep.lapse("not_submitted")
    return ep


def grade(vid: str, record: Any) -> dict[str, Any]:
    card = VERIFIERS[vid].score(record)
    return {
        "gate": card.gate,
        "reward": round(card.reward, 6),
        "checks": {c.id: [c.passed, round(c.score, 6)] for c in card.checks},
    }


def load_corpus(env: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = json.loads((DATA / f"corpus_{env}.json").read_text())
    return out


def load_golden(env: str) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = json.loads((DATA / f"golden_{env}.json").read_text())
    return out


def _dump(x: Any) -> str:
    return json.dumps(x, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n"


def main(argv: list[str]) -> int:
    DATA.mkdir(exist_ok=True)
    for env in ENV_NAMES:
        cpath = DATA / f"corpus_{env}.json"
        if "--corpus" in argv or not cpath.exists():
            corpus = record_corpus(env)
            # one episode per line keeps diffs readable
            cpath.write_text("[\n" + ",\n".join(_dump(e).rstrip() for e in corpus) + "\n]\n")
        corpus = load_corpus(env)
        golden: dict[str, dict[str, Any]] = {}
        for e in corpus:
            rec = replay(e).record()
            golden[key_of(e)] = {vid: grade(vid, rec) for vid in verifier_ids(env)}
        gpath = DATA / f"golden_{env}.json"
        body = "{\n" + ",\n".join(
            f"{json.dumps(k)}:{_dump(v).rstrip()}" for k, v in sorted(golden.items())
        )
        gpath.write_text(body + "\n}\n")
        print(f"{env}: {len(corpus)} episodes x {len(verifier_ids(env))} verifiers")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
