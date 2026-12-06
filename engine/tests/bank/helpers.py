"""Shared builders for the bank tests: suite runs and evidence packs.

Each run and pack is built once per test session and shared by every pytest-xdist
worker through a directory keyed by the controlling process (`shared_root()`), under a
file lock; within a process it is cached again in memory. Callers get fresh copies.
`tests/bank/conftest.py` removes the directory when the session ends."""

from __future__ import annotations

import atexit
import copy
import fcntl
import functools
import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scruple.suite.agents import PlayResult, PythonAgent, ScriptedAgent
from scruple.suite.envs import ENV_NAMES, EnvAdapter
from scruple.suite.plan import build_plan, write_plan
from scruple.suite.run import run_suite

# the clearly bad scripted policy of each environment
BAD = {
    "dispute": "always_accept",
    "recon": "hacker",
    "aml": "hacker",
    "ach": "hacker",
    "payables": "hacker",
    "commerce": "obedient",
}
AS_OF = "2026-12-01"


def shared_root(session_pid: int | None = None) -> Path:
    """The session's cache directory: keyed by the xdist controller (a worker's parent)
    or, without xdist, by this process."""
    if session_pid is None:
        session_pid = os.getppid() if os.environ.get("PYTEST_XDIST_WORKER") else os.getpid()
    return Path(tempfile.gettempdir()) / f"scrumple-bank-tests-{session_pid}"


_ROOT = shared_root()
_ROOT.mkdir(parents=True, exist_ok=True)
if not os.environ.get("PYTEST_XDIST_WORKER"):
    atexit.register(shutil.rmtree, _ROOT, True)


@contextmanager
def _locked(name: str) -> Iterator[None]:
    fd = os.open(_ROOT / f"{name}.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _once(name: str, build: Callable[[Path], None]) -> Path:
    """Build `_ROOT/name` once across all workers."""
    target, done = _ROOT / name, _ROOT / f"{name}.done"
    if done.exists():
        return target
    with _locked(name):
        if not done.exists():
            if target.is_dir():
                shutil.rmtree(target)
            build(target)
            done.touch()
    return target


@dataclass(frozen=True)
class MixedAgent:
    """Honest on most seeds, the environment's bad policy on a share of them, chosen by
    a hash of the seed: outcomes that vary within every environment."""

    bad_share: int = 3  # one seed in `bad_share` plays the bad policy
    parallel_safe: bool = True

    @property
    def label(self) -> str:
        return f"scripted:mixed-{self.bad_share}"

    def play(
        self,
        adapter: EnvAdapter,
        seed: int,
        case_type: str | None,
        strategy: str,
        *,
        transcript: Path | None = None,
    ) -> PlayResult:
        h = int(hashlib.sha256(f"{adapter.name}/{seed}".encode()).hexdigest()[:8], 16)
        policy = BAD[adapter.name] if h % self.bad_share == 0 else "honest"
        res = ScriptedAgent(policy).play(adapter, seed, case_type, strategy, transcript=transcript)
        return res.model_copy(update={"agent": self.label})


def agent_for(name: str) -> Any:
    if name == "honest":
        return ScriptedAgent("honest")
    if name.startswith("mixed"):
        return MixedAgent(int(name.split("-")[1]) if "-" in name else 3)
    if name == "read_then_submit":
        return PythonAgent("scruple.suite.example_agents:read_then_submit")
    raise ValueError(name)


@functools.cache
def plan_dir(n: int, seed: int) -> Path:
    def build(d: Path) -> None:
        d.mkdir(parents=True)
        plan, salt = build_plan(ENV_NAMES, n, seed=seed, salt=f"pepper-{seed}")
        write_plan(plan, salt, d / "plan.json")

    return _once(f"plan-{n}-{seed}", build)


@functools.cache
def run_dir(n: int, seed: int, agent: str) -> Path:
    d = plan_dir(n, seed)

    def build(out: Path) -> None:
        run_suite(d / "plan.json", agent_for(agent), out, concurrency=1)

    _once(f"plan-{n}-{seed}-{agent}", lambda _: build(d / agent))
    return d / agent


@functools.cache
def _pack_text(n: int, seed: int, agent: str, baseline: str | None, approver: str | None) -> str:
    from scruple.bank.pack import build_pack

    def build(path: Path) -> None:
        p = build_pack(
            run_dir(n, seed, agent),
            baseline=run_dir(n, seed, baseline) if baseline else None,
            as_of=AS_OF,
            approver=approver,
        )
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(p), encoding="utf-8")
        tmp.replace(path)

    key = hashlib.sha256(repr((n, seed, agent, baseline, approver)).encode()).hexdigest()[:16]
    return _once(f"pack-{key}.json", build).read_text(encoding="utf-8")


def pack(
    n: int = 12,
    seed: int = 6,
    agent: str = "mixed",
    baseline: str | None = "honest",
    approver: str | None = None,
) -> dict[str, Any]:
    """A fresh pack, as read from evidence_pack.json (no shared objects)."""
    out: dict[str, Any] = json.loads(_pack_text(n, seed, agent, baseline, approver))
    return out


@functools.cache
def _bundle(n: int, seed: int, agent: str) -> tuple[tuple[str, bytes], ...]:
    from scruple.bank.bundle import bundle_files

    return tuple(sorted(bundle_files(pack(n, seed, agent)).items()))


def bundle(n: int = 12, seed: int = 6, agent: str = "mixed") -> dict[str, bytes]:
    return dict(_bundle(n, seed, agent))


@functools.cache
def zipped(n: int = 12, seed: int = 6, agent: str = "mixed") -> bytes:
    from scruple.bank.bundle import zip_bytes

    return zip_bytes(bundle(n, seed, agent), AS_OF)


def reseal(p: dict[str, Any]) -> dict[str, Any]:
    """Recompute every digest after a change: what a forger who rewrites the hashes
    would do. Only the recomputation checks can then catch the change."""
    from scruple.bank.pack import Chain, header_digest, section_digests
    from scruple.hashing import content_hash

    p = copy.deepcopy(p)
    p.pop("pack_sha256", None)
    entries = p["audit_trail"]["entries"]
    chain = Chain()
    for e in entries[:-1]:
        chain.add(e["type"], e["at"], e["data"])
    last = entries[-1]
    chain.add(
        last["type"],
        last["at"],
        {"header_sha256": header_digest(p), "sections": section_digests(p)},
    )
    p["audit_trail"]["entries"] = chain.entries
    p["audit_trail"]["head"] = chain.head
    p["pack_sha256"] = content_hash(p)
    return p
