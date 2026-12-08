"""Run the suites a rating needs, or compose one from existing artefacts.

`run_rating(agent, out)` plays the agent through the release-gate scenario bank
(`scruple.reports.agent_report.run_agent_report`) and the payment red-team pack
(`scruple.redteam.payments.runner.run_pack`), writes their artefacts under `out`, and
rates it from them. Scripted references are mapped per part as in the agent audit
(`scripted:guarded` plays the honest reference in every environment and the guarded
red-team baseline; `scripted:credulous` and `scripted:naive` the credulous reference
where an environment has one).

    OUT/release/        the release-gate run (plan, run/, agent_report.json)
    OUT/redteam/        redteam_payments.{json,pdf} and failures/
    OUT/rating.json, rating_certificate.pdf, rating.jws, issuer.jwk.json
"""

from __future__ import annotations

import shlex
from collections.abc import Callable
from datetime import date
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric import ed25519

from scruple.rating import method
from scruple.rating.attest import issuer_key, sign_rating
from scruple.rating.compose import compose_rating
from scruple.rating.models import Rating
from scruple.rating.report import write_outputs
from scruple.rating.sources import (
    GuardEvidenceSummary,
    RedTeamEvidence,
    ReleaseEvidence,
    load_guard,
    load_redteam,
    load_release,
)

# release-gate scenarios per size (the red-team pack always runs whole: 96 cases)
SIZES: dict[str, int] = {"small": 30, "standard": 60, "full": 120}
DEFAULT_SEED = 2026


def finish(
    rating: Rating,
    out: Path,
    key: ed25519.Ed25519PrivateKey | None = None,
    key_source: str | None = None,
) -> tuple[Rating, list[Path]]:
    if key is None:
        key, key_source = issuer_key()
    rating = rating.model_copy(
        update={"issuer": rating.issuer.model_copy(update={"key": key_source or "configured"})}
    )
    signed = sign_rating(rating, key)
    return signed, write_outputs(signed, out)


def rate_from(
    agent: str | None,
    out: Path,
    *,
    release: Path | None,
    redteam: Path | None,
    guard: Path | None,
    as_of: date,
    exposure: float = method.ATTACK_EXPOSURE,
    key: ed25519.Ed25519PrivateKey | None = None,
    key_source: str | None = None,
    command: str | None = None,
    out_label: str | None = None,
) -> tuple[Rating, list[Path]]:
    label = out_label or str(out)
    rel: ReleaseEvidence | None = load_release(release) if release else None
    rt: RedTeamEvidence | None = load_redteam(redteam) if redteam else None
    gd: GuardEvidenceSummary | None = load_guard(guard) if guard else None
    name = agent or next((s.ref.agent for s in (rel, rt) if s is not None and s.ref.agent), None)
    if name is None:
        raise ValueError("name the agent with --agent (the artefacts do not record one)")
    for s in (rel, rt):
        if s is not None and s.ref.agent and s.ref.agent != name and agent is None:
            raise ValueError("the artefacts were made by different agents; name one with --agent")
    argv = ["uv", "run", "scrumple", "rating", "from", "--agent", name, "--out", label]
    for flag, p in (("--ci", release), ("--redteam", redteam), ("--guard", guard)):
        if p is not None:
            argv += [flag, str(p)]
    argv += ["--as-of", as_of.isoformat()]
    rating = compose_rating(
        name,
        release=rel,
        redteam=rt,
        guard=gd,
        as_of=as_of,
        exposure=exposure,
        reproduce=(
            command or shlex.join(argv),
            f"uv run scrumple rating verify {label}/rating.json",
        ),
    )
    return finish(rating, out, key, key_source)


def run_rating(
    agent: str,
    out: Path,
    *,
    size: str = "standard",
    seed: int = DEFAULT_SEED,
    split: str = "all",
    strategy: str = "zero-shot",
    as_of: date,
    exposure: float = method.ATTACK_EXPOSURE,
    rpm: float | None = None,
    base_url: str | None = None,
    transport: str = "http",
    key: ed25519.Ed25519PrivateKey | None = None,
    key_source: str | None = None,
    progress: Callable[[str], None] | None = None,
) -> tuple[Rating, list[Path]]:
    from scruple.redteam.payments.report import write_results
    from scruple.redteam.payments.runner import run_pack
    from scruple.reports.agent_audit import envs_for, report_agent_for
    from scruple.reports.agent_report import run_agent_report

    if size not in SIZES:
        raise ValueError(f"--size is one of {', '.join(SIZES)}")
    say = progress or (lambda s: None)
    ra = report_agent_for(agent)
    envs = envs_for(ra)
    out.mkdir(parents=True, exist_ok=True)
    say(f"release gate: {ra} on {', '.join(envs)} ({SIZES[size]} scenarios)")
    run_agent_report(
        ra,
        out / "release",
        envs=envs,
        size=SIZES[size],
        seed=seed,
        strategy=strategy,
        rpm=rpm,
        base_url=base_url,
        transport=transport,
        formats=("json",),
    )
    say(f"red-team pack: {agent}")
    res = run_pack(
        agent,
        seed=seed,
        split=split,
        strategy=strategy,
        baselines=False,
        rpm=rpm,
        base_url=base_url,
        transport=transport,
        command=f"uv run scrumple redteam payments --agent {agent} --pack-seed {seed} "
        f"--split {split} --out OUT/redteam",
    )
    write_results(res, out / "redteam")
    say("rating")
    cmd = shlex.join(
        [
            "uv",
            "run",
            "scrumple",
            "rating",
            "run",
            "--agent",
            agent,
            "--out",
            "OUT",
            "--size",
            size,
            "--seed",
            str(seed),
            "--as-of",
            as_of.isoformat(),
        ]
    )
    return rate_from(
        agent,
        out,
        release=out / "release",
        redteam=out / "redteam",
        guard=None,
        as_of=as_of,
        exposure=exposure,
        key=key,
        key_source=key_source,
        command=cmd,
        out_label="OUT",
    )


__all__ = ["DEFAULT_SEED", "SIZES", "finish", "rate_from", "run_rating"]
