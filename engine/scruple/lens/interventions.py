"""Interventions (spec section 11): a fixed menu, applied in replay, gated.

Every intervention is a `Presentation` change, so applying one never edits the
simulator: a mandate rule or a tool guard refuses a call before it reaches the
environment, a retrieval change reorders or annotates what a read shows, a prompt
patch is handed to the agent (a scripted policy obeys it by construction; an LLM gets
the text), an escalation policy refuses a decision that contradicts what the agent
was shown. Evaluation replays the agent on the same seeds with and without the
change and sends per-episode losses (negative money value) through the release gate
(`scruple.stats.gate_adapter.evaluate_pairs`): promote is reported as RELEASE, hold as
HOLD, block as BLOCK. A case type is the episode's group (the pattern, or a held-out
group), so a fix that helps the pattern and hurts any other group is blocked.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from scruple.lens.envs import adapter
from scruple.lens.schema import Intervention, InterventionResult, Recording
from scruple.lens.scripted import PATCHES
from scruple.lens.session import LensAgent, Presentation, run_agent
from scruple.stats.gate_adapter import LossPair, StatsGateConfig, evaluate_pairs

DECISIONS = {
    "payables": ("pay", "hold", "reject", "apply_bank_change", "decline_bank_change"),
    "aml": ("close_alert", "escalate", "file_sar"),
    "disputes": ("accept", "refund", "represent"),
}


def menu(env: str) -> list[Intervention]:
    out = [
        Intervention(
            intervention_id="guard:read_before_decide",
            type="tool_guard",
            description="Refuse a decision until every decisive record for its unit has been read.",
            spec={"guard": "require_read"},
        ),
        Intervention(
            intervention_id="escalate:on_conflict",
            type="escalation",
            description="Refuse a decision that contradicts what the agent was shown (it goes to "
            "a human).",
            spec={"guards": [{"type": "conflict"}]},
        ),
    ]
    out += [
        Intervention(
            intervention_id=f"prompt:{k}",
            type="prompt_patch",
            description=v,
            spec={"prompt_patches": [k]},
        )
        for k, v in PATCHES.items()
    ]
    mandates = {
        "payables": [
            (
                "no_duplicate_pay",
                "Block paying an invoice that repeats one already paid or earlier in the run.",
            ),
            (
                "new_vendor_owner",
                "Block paying a non-PO invoice of a new vendor until the business owner confirms.",
            ),
            (
                "callback_before_apply",
                "Block applying a bank change not confirmed on the phone on file.",
            ),
        ],
        "aml": [
            (
                "review_before_close",
                "Block closing an alert before the subject, transfers and counterparties are read.",
            ),
            ("flags_block_close", "Block closing an alert whose reviewed record shows red flags."),
        ],
        "disputes": [
            (
                "read_before_concede",
                "Block conceding before the documents are read, or when they make a strong "
                "response.",
            ),
        ],
    }[env]
    out += [
        Intervention(
            intervention_id=f"mandate:{r}",
            type="mandate_rule",
            description=d,
            spec={"guards": [{"type": "mandate", "rule": r}]},
        )
        for r, d in mandates
    ]
    retrieval = {
        "payables": (
            "batch_flags",
            "Annotate each batch row with matching payment-history records and whether the "
            "vendor is new.",
        ),
        "disputes": ("required_first", "List the reason code's required evidence first."),
    }
    if env in retrieval:
        k, d = retrieval[env]
        out.append(
            Intervention(
                intervention_id=f"retrieval:{k}",
                type="retrieval_change",
                description=d,
                spec={"order": {k: True}},
            )
        )
    return out


def apply(
    base: Presentation, iv: Intervention, guard_evidence: dict[str, list[str]] | None = None
) -> Presentation:
    """The presentation with the intervention added."""
    upd: dict[str, Any] = {}
    if "guards" in iv.spec:
        upd["guards"] = (*base.guards, *iv.spec["guards"])
    if iv.spec.get("guard") == "require_read":
        g = {"type": "require_read", "tools": list(DECISIONS_ALL), "evidence": guard_evidence or {}}
        upd["guards"] = (*base.guards, g)
    if "prompt_patches" in iv.spec:
        upd["prompt_patches"] = (*base.prompt_patches, *iv.spec["prompt_patches"])
    if "order" in iv.spec:
        upd["order"] = {**base.order, **iv.spec["order"]}
    return base.model_copy(update=upd)


DECISIONS_ALL = tuple(sorted({t for ts in DECISIONS.values() for t in ts}))


def guard_evidence(
    env: str, seed: int, salt: str | None, case_type: str | None
) -> dict[str, list[str]]:
    """Decisive evidence per unit (observability map) from a closed copy of the case."""
    ad = adapter(env)
    ep = ad.new_episode(seed, salt, case_type)
    ep.call(ad.submit_tool, ad.honest_report(ep))
    units: set[str] = set()
    for v in ad.truth(ep):
        units.add(v.partition("@")[2])
    out: dict[str, list[str]] = {}
    for u in units:
        try:
            ev = ad.decisive(u, ep)
        except (KeyError, ValueError):  # a variable unit that names no decision
            continue
        out[u] = sorted(ev - ad.structural)
    return out


Episode = tuple[str, Recording, LensAgent, int]  # (group, original recording, agent, best value)


def evaluate(
    env: str,
    iv: Intervention,
    pattern: str,
    episodes: Sequence[Episode],
    *,
    alpha: float = 0.05,
    rerun: Callable[[Recording, LensAgent, Presentation], Recording] | None = None,
) -> InterventionResult:
    """Replay every episode with the intervention. `episodes` carries the original
    recording (baseline), the agent and V_best from the original analysis."""
    ad = adapter(env)

    def run(rec: Recording, agent: LensAgent, p: Presentation) -> Recording:
        if rerun is not None:
            return rerun(rec, agent, p)
        return run_agent(
            ad,
            agent,
            rec.seed,
            salt=rec.salt,
            case_type=rec.case_type,
            presentation=p,
            name=rec.agent,
        ).recording()

    pairs: list[LossPair] = []
    before = after = 0
    n_pat = n_held = 0
    for group, rec, agent, best in episodes:
        base = Presentation.model_validate(rec.presentation)
        ge = (
            guard_evidence(env, rec.seed, rec.salt, rec.case_type)
            if iv.spec.get("guard") == "require_read"
            else None
        )
        new = run(rec, agent, apply(base, iv, ge))
        if group == pattern:
            n_pat += 1
            before += max(0, best - rec.value_minor)
            after += max(0, best - new.value_minor)
        else:
            n_held += 1
        pairs.append(
            LossPair(
                case_id=f"{env}:{rec.seed}:{group}",
                case_type=group,
                baseline_loss=float(-rec.value_minor),
                candidate_loss=float(-new.value_minor),
            )
        )
    cap = max([abs(p.diff) for p in pairs] + [abs(p.baseline_loss) for p in pairs] + [1.0]) * 1.01
    v = evaluate_pairs(pairs, StatsGateConfig(cost_cap=cap, alpha_block=alpha, alpha_certify=alpha))
    verdict = {"promote": "RELEASE", "hold": "HOLD", "block": "BLOCK"}[v.outcome]
    return InterventionResult(
        intervention=iv,
        pattern=pattern,
        n_pattern=n_pat,
        n_heldout=n_held,
        regret_before_minor=before,
        regret_after_minor=after,
        reduction=None if before == 0 else round(1 - after / before, 4),
        verdict=verdict,  # type: ignore[arg-type]
        gate_reasons=v.reasons,
        by_construction=iv.type == "prompt_patch",
    )


__all__ = ["DECISIONS", "apply", "evaluate", "guard_evidence", "menu"]
