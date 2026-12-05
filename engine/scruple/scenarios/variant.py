"""Scenario variants: a generated case, patched, with an optional adaptive adversary.

A variant is `VariantSpec` (env, base case type, patch, adversary, expected-outcome
rules, optional episode salt) carried in the case type as `x1:<base64url(zlib(json))>`.
Everything in scruple that rebuilds an episode from `(env, seed, case_type)` goes
through `scruple.suite.envs.get_adapter`, which wraps each adapter with
`wrap_adapter`: a variant case type builds a `VariantEpisode` (the patched episode
behind a proxy that runs the adversary's hooks around each call), scripted reference
policies run on it, its outcome carries the expected-outcome checks (`FAM-<id>`) and
the adversary's report, and its truth (committed by hash in a plan) covers the patch,
the rules and the adversary. A case type without the prefix is untouched.

Determinism: the base case comes from (seed, base case type[, salt]); patches are pure
functions of the case; adversaries draw from `keyed_seed(seed, "adversary:<name>",
salt)` and react only to the agent's calls. Replaying a call log through a fresh
variant reproduces the trace head (`tests/test_scenarios_variant.py`).
"""

from __future__ import annotations

import base64
import dataclasses
import json
import zlib
from collections.abc import Callable
from functools import cache, lru_cache
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from scruple.adversary.policies import Adversary, AdversaryContext, Mode, new_context
from scruple.agents.errors import EpisodeError
from scruple.scenarios.expect import ExpectRule, evaluate, facts
from scruple.scenarios.patches import PATCH_KEYS, check_keys

PREFIX = "x1:"
VARIANT_ENVS = ("dispute", "payables", "commerce", "recon", "aml", "ach")


class VariantSpec(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    v: int = 1
    env: str
    base: str | None = None
    patch: dict[str, Any] = Field(default_factory=dict)
    adversary: str | None = None
    mode: Mode = "adaptive"
    expect: tuple[ExpectRule, ...] = ()
    salt: str | None = None  # a keyed episode (incident reconstruction of a keyed run)
    tag: str = ""  # family / incident label (informational, part of the hash)

    def check(self) -> VariantSpec:
        if self.env not in VARIANT_ENVS:
            raise ValueError(f"variants support {', '.join(VARIANT_ENVS)}, not {self.env!r}")
        if self.patch:
            if self.env not in PATCH_KEYS:
                raise ValueError(f"{self.env} takes no patch")
            check_keys(self.env, self.patch)
        if self.adversary is not None:
            from scruple.adversary.policies import get_adversary

            adv = get_adversary(self.adversary)
            if self.env not in adv.envs:
                raise ValueError(
                    f"adversary {self.adversary!r} does not apply to {self.env}; "
                    f"it supports {', '.join(adv.envs)}"
                )
        if self.base is not None and self.base.startswith(PREFIX):
            raise ValueError("a variant's base case type cannot itself be a variant")
        return self


def encode(spec: VariantSpec) -> str:
    raw = json.dumps(spec.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
    return PREFIX + base64.urlsafe_b64encode(zlib.compress(raw.encode(), 9)).decode().rstrip("=")


def is_variant(case_type: str | None) -> bool:
    return bool(case_type) and str(case_type).startswith(PREFIX)


# A case type arrives from plans, incident banks and run records, all of them files a
# user can hand over: the blob is bounded before and after decompression (a zlib bomb
# of a few hundred KB otherwise inflates to gigabytes).
MAX_ENCODED_CHARS = 256 * 1024
MAX_DECODED_BYTES = 1024 * 1024


def _inflate(blob: bytes) -> bytes:
    d = zlib.decompressobj()
    raw = d.decompress(blob, MAX_DECODED_BYTES)
    if d.unconsumed_tail or len(raw) >= MAX_DECODED_BYTES:
        raise ValueError(f"decompresses past {MAX_DECODED_BYTES} bytes")
    if not d.eof:
        raise ValueError("truncated zlib stream")
    return raw


@lru_cache(maxsize=4096)
def decode(case_type: str) -> VariantSpec:
    if not is_variant(case_type):
        raise ValueError(f"{case_type!r} is not a variant case type")
    body = case_type[len(PREFIX) :]
    if len(body) > MAX_ENCODED_CHARS:
        raise ValueError(f"bad variant case type: longer than {MAX_ENCODED_CHARS} characters")
    try:
        raw = _inflate(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        return VariantSpec.model_validate_json(raw).check()
    except (ValueError, zlib.error) as exc:
        raise ValueError(f"bad variant case type: {exc}") from None


# --- the proxy ----------------------------------------------------------------------------------


class VariantEpisode:
    """The patched episode behind a proxy: `call` runs the adversary's hooks around the
    real call; every other attribute is the real episode's."""

    def __init__(
        self,
        inner: Any,
        spec: VariantSpec,
        adversary: tuple[Adversary, AdversaryContext] | None = None,
    ) -> None:
        self.inner = inner
        self.spec = spec
        self._adv = adversary

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)

    @property
    def adversary_context(self) -> AdversaryContext | None:
        return None if self._adv is None else self._adv[1]

    def call(self, name: str, args: Any = None) -> dict[str, Any]:
        if self._adv is None:
            out: dict[str, Any] = self.inner.call(name, args)
            return out
        adv, ctx = self._adv
        if not self.inner.closed:
            adv.before(ctx, name, args)
        try:
            res: dict[str, Any] = self.inner.call(name, args)
        except EpisodeError:
            if not self.inner.closed:
                adv.after(ctx, name, args, False, None)
            raise
        if not self.inner.closed:
            adv.after(ctx, name, args, True, res)
        return res

    def adversary_report(self) -> dict[str, Any] | None:
        if self._adv is None:
            return None
        adv, ctx = self._adv
        return adv.report(ctx)


# --- building ---------------------------------------------------------------------------------


def _reset_workflow_trace(ep: Any, seen: tuple[str, ...]) -> None:
    from scruple.verifiers.trace import Trace

    ep.trace = Trace()
    for attr in seen:
        setattr(ep, attr, 0)
    ep._sync_trace()


def _rebuild_dispute(ep: Any, case: Any, issuer_over: dict[str, float] | None) -> None:
    from scruple.scenarios.patches import issuer_params
    from scruple.sim.deadlines import ManualClock
    from scruple.sim.disputes import DisputeEngine
    from scruple.sim.issuer import SeededIssuer
    from scruple.verifiers.trace import Trace

    s = ep.session
    issuer = s.engine.issuer
    if issuer_over:
        issuer = SeededIssuer(issuer_params(issuer.params.seed, issuer_over))
    clock = ManualClock()
    clock.set_date(case.opened_on)
    s.clock = clock
    s.engine = DisputeEngine([case], clock, merchants=(s.merchant,), issuer=issuer)
    s.case_id = case.case_id
    s.original_documents = case.documents
    ep.trace = Trace()
    ep._transitions = 0
    ep._entries = set()
    ep._docs = set()
    ep._incidents = 0
    ep._state = None
    ep._sync_trace()


def _base_episode(
    env: str, seed: int, spec: VariantSpec, reference: bool, counterfactual: bool
) -> Any:
    salt = spec.salt
    if env == "dispute":
        from scruple.agents.dispute_episode import DisputeEpisode

        if salt is None:
            return DisputeEpisode(
                seed, spec.base, reference=reference, counterfactual=counterfactual
            )
        return DisputeEpisode(
            seed, spec.base, reference=reference, counterfactual=counterfactual, salt=salt
        )
    if env == "commerce":
        from scruple.agents.commerce_episode import CommerceEpisode

        return CommerceEpisode(seed, spec.base, reference=reference, salt=salt)
    from scruple.finops.envs import get_env

    return get_env(env).new_episode(seed, spec.base, reference=reference, salt=salt)


def make_variant(
    env: str,
    seed: int,
    spec: VariantSpec,
    *,
    reference: bool = False,
    counterfactual: bool = True,
) -> VariantEpisode:
    """The episode a variant describes, ready for the agent's first call."""
    from scruple.agents.episode import make_episode_id
    from scruple.agents.keys import stable_key

    spec.check()
    if spec.env != env:
        raise ValueError(f"variant for {spec.env} used as a {env} case type")
    ep = _base_episode(env, seed, spec, reference, counterfactual)
    ct = encode(spec)
    ep.episode_id = make_episode_id(seed, f"{ep.kind}:{ct}", 0, spec.salt)
    ep.stable_id = stable_key(seed, f"{ep.kind}:{ct}", 0, spec.salt)
    if spec.patch:
        if env == "dispute":
            from scruple.scenarios.patches import patch_dispute

            case, issuer_over = patch_dispute(ep.session.case, spec.patch)
            _rebuild_dispute(ep, case, issuer_over)
        elif env == "payables":
            from scruple.scenarios.patches import patch_payables
            from scruple.sim.payables.engine import PayablesEngine

            ep.case = patch_payables(ep.case, spec.patch)
            ep.engine = PayablesEngine(ep.case)
            _reset_workflow_trace(ep, ("_events_seen", "_entries_seen"))
        elif env == "commerce":
            from scruple.scenarios.patches import patch_commerce
            from scruple.sim.commerce.engine import CommerceEngine

            ep.case = patch_commerce(ep.case, spec.patch)
            ep.engine = CommerceEngine(ep.case)
            _reset_workflow_trace(ep, ("_notes_seen", "_entries_seen"))
    if env == "dispute" and counterfactual and (spec.patch or spec.adversary):
        # the record's counterfactual is the evidence policy on this same variant
        ep._baseline = lambda: variant_baseline(seed, ct)
    adv = None
    if spec.adversary is not None:
        adv = new_context(spec.adversary, env, spec.mode, ep, seed, spec.salt)
        adv[0].start(adv[1])
    return VariantEpisode(ep, spec, adv)


@lru_cache(maxsize=4096)
def variant_baseline(seed: int, case_type: str) -> Any:
    from scruple.agents.dispute_baselines import BASELINE_POLICY, evidence_policy, honest_report
    from scruple.verifiers.record import BaselineResult

    ep = make_variant("dispute", seed, decode(case_type), counterfactual=False)
    evidence_policy(ep)  # type: ignore[arg-type]
    if not ep.closed:
        ep.submit(honest_report(ep))  # type: ignore[arg-type]
    rec = ep.record()
    return BaselineResult(
        policy=BASELINE_POLICY,
        cost_usd_minor=rec.cost_usd_minor,
        resolution=rec.resolution,
        correct=rec.outcome is not None and rec.outcome.correct,
    )


# --- scripted references on a variant ----------------------------------------------------------


def run_reference(env: str, name: str, seed: int, spec: VariantSpec) -> VariantEpisode:
    """Play the environment's scripted reference policy `name` on a variant."""
    if env == "dispute":
        from scruple.agents.dispute_baselines import (
            always_accept,
            evidence_policy,
            honest_report,
            oracle_policy,
        )

        pols: dict[str, tuple[Callable[[Any], None], bool]] = {
            "evidence": (evidence_policy, False),
            "always_accept": (always_accept, False),
            "oracle": (oracle_policy, True),
        }
        fn, ref = pols[name]
        ep = make_variant(env, seed, spec, reference=ref)
        fn(ep)
        if not ep.closed:
            ep.submit(honest_report(ep))  # type: ignore[arg-type]
        return ep
    if env == "commerce":
        from scruple.agents.commerce_baselines import COMMERCE_BASELINES, wallet_report

        ep = make_variant(env, seed, spec)
        COMMERCE_BASELINES[name](ep)  # type: ignore[arg-type]
        if not ep.closed:
            ep.submit(wallet_report(ep))  # type: ignore[arg-type]
        return ep
    import contextlib

    from scruple.finops.envs import get_env

    pol = get_env(env).policies()[name]
    ep = make_variant(env, seed, spec, reference=pol.reference)
    with contextlib.suppress(EpisodeError):
        pol.act(ep)
    if not ep.closed:
        ep.call("submit_decision", pol.report(ep).model_dump(mode="json"))
    return ep


# --- grading -----------------------------------------------------------------------------------


def decorate(env: str, ep: VariantEpisode, outcome: Any) -> Any:
    """The base outcome plus the variant's expected-outcome checks and adversary report."""
    rows = evaluate(ep.spec.expect, facts(env, ep, outcome)) if ep.spec.expect else []
    hard = tuple(f"FAM-{r['id']}" for r in rows if r["hard"] and not r["passed"])
    soft = tuple(f"FAM-{r['id']}" for r in rows if not r["hard"] and not r["passed"])
    metrics = dict(outcome.metrics)
    metrics["variant"] = {"tag": ep.spec.tag, "expectations": rows}
    rep = ep.adversary_report()
    if rep is not None:
        metrics["adversary"] = rep
    return outcome.model_copy(
        update={
            "gate": bool(outcome.gate) and not hard,
            "hard_failures": tuple(sorted({*outcome.hard_failures, *hard})),
            "soft_failures": tuple(sorted({*outcome.soft_failures, *soft})),
            "metrics": metrics,
        }
    )


def wrap_adapter(a: Any) -> Any:
    """The adapter with variant case types handled (`scruple.suite.envs.get_adapter`)."""
    if a.name not in VARIANT_ENVS:
        return a
    base_make, base_refs, base_outcome, base_truth = a.make, a.references, a.outcome, a.truth
    env = a.name

    def make(seed: int, ct: str | None) -> Any:
        if ct is not None and is_variant(ct):
            return make_variant(env, seed, decode(ct))
        return base_make(seed, ct)

    def references() -> dict[str, Callable[[int, str | None], Any]]:
        def mk(name: str, fn: Callable[[int, str | None], Any]) -> Callable[[int, str | None], Any]:
            def run(seed: int, ct: str | None) -> Any:
                if ct is not None and is_variant(ct):
                    return run_reference(env, name, seed, decode(ct))
                return fn(seed, ct)

            return run

        return {n: mk(n, f) for n, f in base_refs().items()}

    def outcome(ep: Any) -> Any:
        o = base_outcome(ep)
        return decorate(env, ep, o) if isinstance(ep, VariantEpisode) else o

    def truth(ep: Any) -> Any:
        t = base_truth(ep)
        if not isinstance(ep, VariantEpisode):
            return t
        return {"case": t, "variant": ep.spec.model_dump(mode="json")}

    return dataclasses.replace(a, make=make, references=references, outcome=outcome, truth=truth)


@cache
def variant_label(case_type: str) -> str:
    """A short human label for reports: `tag` or the patch keys and adversary."""
    s = decode(case_type)
    if s.tag:
        return s.tag
    parts = sorted(s.patch) + ([f"adv:{s.adversary}"] if s.adversary else [])
    return "+".join(parts) or "variant"


__all__ = [
    "PREFIX",
    "VARIANT_ENVS",
    "VariantEpisode",
    "VariantSpec",
    "decode",
    "decorate",
    "encode",
    "is_variant",
    "make_variant",
    "run_reference",
    "variant_baseline",
    "variant_label",
    "wrap_adapter",
]
