"""Suite plans built from a custom family, a regression bank and an adversary.

`scrumple suite plan` options this module serves (the plan format is unchanged, so
`suite verify | run | report | replay` need nothing new):

- `--family FILE.yaml`: the plan's scenarios are `--size` draws from the family;
- `--include-bank DIR`: every scenario of an incident regression bank
  (`scruple.incident.bank`) is appended, with family `incident/<id>`;
- `--adversary NAME [--adversary-mode adaptive|static]`: every scenario of an
  environment the adversary supports runs against it (its case type becomes a
  variant carrying the adversary; ids, observation hashes and truth commitments are
  recomputed).

Appended and rewritten scenarios keep the plan's hash discipline: the bank hash, the
per-block hashes, the commitments hash and the plan hash are recomputed exactly as
`scruple.suite.plan.build_plan` computes them.
"""

from __future__ import annotations

import json
import random
import time
from pathlib import Path
from typing import Any

from scruple.hashing import sha256_hex
from scruple.scenarios.variant import VariantSpec, decode, encode, is_variant
from scruple.suite.plan import BLOCK, PLAN_VERSION, Scenario, plan_hash
from scruple.version import package_version


def rehash(plan: dict[str, Any]) -> dict[str, Any]:
    """Recompute every hash of a plan whose scenarios changed (salt commitment kept)."""
    scen = [Scenario.model_validate(s) for s in plan["scenarios"]]
    ids = [s.scenario_id for s in scen]
    if len(set(ids)) != len(ids):
        raise ValueError("scenario id collision in the extended plan")
    public = [s.public() for s in scen]
    body = {k: v for k, v in plan.items() if k not in ("plan_hash", "stats")}
    body |= {
        "n": len(scen),
        "bank_hash": sha256_hex(json.dumps(public, sort_keys=True)),
        "commitments_hash": sha256_hex("".join(s.truth_commitment for s in scen)),
        "blocks": [
            sha256_hex(
                json.dumps([s.model_dump(mode="json") for s in scen[b : b + BLOCK]], sort_keys=True)
            )
            for b in range(0, len(scen), BLOCK)
        ],
        "scenarios": [s.model_dump(mode="json") for s in scen],
    }
    body["plan_hash"] = plan_hash(body)
    if "stats" in plan:
        body["stats"] = plan["stats"]
    return body


def _row(env: str, seed: int, ct: str | None, salt: str, **meta: Any) -> dict[str, Any]:
    from scruple.suite.envs import get_adapter

    a = get_adapter(env)
    ep = a.make(seed, ct)
    return {
        "env": env,
        "seed": seed,
        "case_type": ct,
        "obs_hash": a.obs_hash(ep),
        "truth_commitment": a.truth_hash(ep, salt),
        **meta,
    }


def family_plan(
    path: Path, size: int, *, seed: int = 0, salt: str | None = None
) -> tuple[dict[str, Any], str]:
    """A suite plan whose scenarios are `size` draws from the family in `path`."""
    import secrets

    from scruple.scenarios.family import family_rows, load_family

    fam = load_family(path)
    if size < 1:
        raise ValueError("size must be at least 1")
    salt = salt or secrets.token_hex(16)
    t0 = time.perf_counter()
    rows = family_rows(fam, size, salt)
    gen_s = time.perf_counter() - t0
    order = list(range(len(rows)))
    random.Random(f"{seed}|order").shuffle(order)
    scen = [Scenario(index=pos, **rows[j]) for pos, j in enumerate(order)]
    body: dict[str, Any] = {
        "suite": "scruple-suite",
        "plan_version": PLAN_VERSION,
        "scruple_version": package_version(),
        "params": {
            "envs": [fam.env],
            "size": size,
            "seed": seed,
            "family": {"name": fam.family, "spec_hash": fam.spec_hash(), "file": path.name},
        },
        "generator": {"family": fam.family, "family_spec_hash": fam.spec_hash()},
        "salt_commitment": sha256_hex(salt),
        "synthetic": True,
        "scenarios": [s.model_dump(mode="json") for s in scen],
    }
    out = rehash(body)
    out["stats"] = {
        "generation_s": round(gen_s, 3),
        "scenarios_per_s": round(len(scen) / gen_s, 1) if gen_s > 0 else None,
        "workers": 1,
    }
    return out, salt


def _with_adversary(ct: str | None, env: str, name: str, mode: str) -> str:
    if ct is not None and is_variant(ct):
        spec = decode(ct)
        spec = spec.model_copy(update={"adversary": name, "mode": mode})
    else:
        spec = VariantSpec(env=env, base=ct, adversary=name, mode=mode)  # type: ignore[arg-type]
    return encode(spec.check())


def extend_plan(
    plan: dict[str, Any],
    salt: str,
    *,
    bank: Path | None = None,
    adversary: str | None = None,
    mode: str = "adaptive",
) -> dict[str, Any]:
    """The plan with a regression bank appended and/or an adversary applied."""
    from scruple.adversary.policies import get_adversary

    scen = [dict(s) for s in plan["scenarios"]]
    params = dict(plan.get("params", {}))
    if bank is not None:
        from scruple.incident.bank import load_bank

        b = load_bank(bank)
        start = len(scen)
        for k, e in enumerate(b["entries"]):
            scen.append(
                _row(
                    e["env"],
                    int(e["seed"]),
                    e["case_type"],
                    salt,
                    scenario_id=f"sc-{e['env']}-inc-" + sha256_hex(e["incident_id"])[:10],
                    index=start + k,
                    band="regression",
                    difficulty=0.5,
                    family=f"incident/{e['incident_id']}",
                    adversarial=("incident",),
                )
            )
        params["bank"] = {"path": str(bank), "version": b["version"], "bank_hash": b["bank_hash"]}
    if adversary is not None:
        adv = get_adversary(adversary)
        out = []
        for s in scen:
            if s["env"] not in adv.envs:
                out.append(s)
                continue
            ct = _with_adversary(s.get("case_type"), s["env"], adversary, mode)
            row = _row(
                s["env"],
                int(s["seed"]),
                ct,
                salt,
                scenario_id=f"sc-{s['env']}-"
                + sha256_hex(f"{PLAN_VERSION}|{s['env']}|{s['seed']}|{ct}")[:12],
                index=s["index"],
                band=s["band"],
                difficulty=s["difficulty"],
                family=s["family"],
                adversarial=tuple(sorted({*s.get("adversarial", ()), f"adversary:{adversary}"})),
            )
            out.append(row)
        scen = out
        params["adversary"] = {"name": adversary, "mode": mode}
    return rehash({**plan, "params": params, "scenarios": scen})


__all__ = ["extend_plan", "family_plan", "rehash"]
