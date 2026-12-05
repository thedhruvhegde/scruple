"""Contracts of the newer features over many recorded episodes: incident import (external
logs in the Lens jsonl, MCP and OTel formats) and the regression bank, and the facts the
scenario-family expected-outcome rules read.

Incident import, per (environment, policy, seed) external log:
- the import is deterministic (same bytes, same incident: id, seed, case type);
- the incident names its environment and source hash, reports its fidelity as the
  weakest of its conditions, and its case type is a valid variant of that environment
  (a fresh episode can be built from it);
- the same agent run logged as MCP JSON-RPC or as OTel spans reconstructs a case too;
- environments without an external reconstruction refuse the log with a ValueError.

Bank: add is idempotent by source hash and versioned, the hash covers the entries, a
hand edit is detected, remove and get round-trip, unknown ids are refused.

Facts (`scruple.scenarios.expect.facts`) agree with the closed episode's own outcome and
score in every environment that has them.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any

import pytest

from scruple.incident.bank import add_incident, get_incident, load_bank, remove_incident
from scruple.incident.importer import Incident, import_incident
from scruple.scenarios.expect import facts
from scruple.scenarios.variant import is_variant
from tests.sweep import _harness as hx

EXTERNAL_ENVS = ("dispute", "payables", "commerce")
SEEDS = range(4)


class _Log:
    """Wraps an episode; records each call as an external agent's log would (jsonl)."""

    def __init__(self, ep: Any) -> None:
        self.ep = ep
        self.lines = [json.dumps({"type": "meta", "agent": "external-agent@1"})]
        self.calls: list[tuple[str, Any, Any, bool]] = []

    def __getattr__(self, k: str) -> Any:
        return getattr(self.ep, k)

    def call(self, tool: str, args: Any = None) -> Any:
        try:
            r = self.ep.call(tool, args)
        except Exception as exc:
            self.lines.append(json.dumps({"type": "tool_call", "name": tool, "args": args,
                                          "ok": False, "error": str(exc)}))  # fmt: skip
            self.calls.append((tool, args, None, False))
            raise
        self.lines.append(
            json.dumps({"type": "tool_call", "name": tool, "args": args, "result": r}, default=str)
        )
        self.calls.append((tool, args, r, True))
        return r


def _external_log(env: str, pol: str, seed: int) -> _Log:
    ep = hx.make(env, seed, None)
    log = _Log(ep)
    for tool, args in hx.agent_calls(env, hx.played(env, pol, seed, None)):
        if ep.closed:
            break
        with contextlib.suppress(Exception):
            log.call(tool, args)
    log.lines.append(json.dumps({"type": "outcome", "value_minor": -1, "labels": {}}))
    return log


CASES = [
    pytest.param(env, pol, seed, id=f"{env}-{pol}-s{seed}")
    for env in EXTERNAL_ENVS
    for pol in hx.policies(env)
    if pol != "oracle"
    for seed in SEEDS
]


@pytest.mark.parametrize(("env", "pol", "seed"), CASES)
def test_an_external_log_imports_to_a_valid_deterministic_incident(
    env: str, pol: str, seed: int
) -> None:
    raw = "\n".join(_external_log(env, pol, seed).lines)
    a = import_incident(raw, env, fmt="jsonl")
    b = import_incident(raw, env)  # detected format
    assert a == b
    assert a.env == env and a.source_format == "jsonl" and not a.replayable
    assert a.incident_id == "inc-" + a.source_sha256[:10]
    assert a.case_type is not None and is_variant(a.case_type)
    statuses = {c.status for c in a.conditions}
    assert statuses <= {"reconstructed", "approximated", "missing"} and a.conditions
    if "missing" in statuses:
        assert a.fidelity != "exact"
    ep = hx.adapter(env).make(a.seed, a.case_type)  # the reconstruction is a playable case
    assert not ep.closed


def _as_mcp(log: _Log) -> str:
    lines = []
    for i, (tool, args, res, ok) in enumerate(log.calls):
        lines.append(json.dumps({"jsonrpc": "2.0", "id": i, "method": "tools/call",
                                 "params": {"name": tool, "arguments": args or {}}}))  # fmt: skip
        body: dict[str, Any] = {"jsonrpc": "2.0", "id": i}
        if ok:
            body["result"] = {"structuredContent": res}
        else:
            body["error"] = {"code": -32000, "message": "refused"}
        lines.append(json.dumps(body, default=str))
    return "\n".join(lines)


def _as_otel(log: _Log) -> str:
    spans = []
    for i, (tool, args, res, ok) in enumerate(log.calls):
        spans.append({
            "name": f"execute_tool {tool}",
            "spanId": f"{i:016x}",
            "startTimeUnixNano": i + 1,
            "status": {"code": "STATUS_CODE_OK" if ok else "STATUS_CODE_ERROR"},
            "attributes": {
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": tool,
                "gen_ai.tool.call.arguments": json.dumps(args or {}),
                "gen_ai.tool.call.result": json.dumps(res, default=str),
            },
        })  # fmt: skip
    return json.dumps(spans)


@pytest.mark.parametrize("fmt", ["mcp", "otel"])
@pytest.mark.parametrize(("env", "pol", "seed"), CASES[::3])
def test_the_same_run_in_other_formats_reconstructs_a_case(
    fmt: str, env: str, pol: str, seed: int
) -> None:
    log = _external_log(env, pol, seed)
    raw = _as_mcp(log) if fmt == "mcp" else _as_otel(log)
    inc = import_incident(raw, env, fmt=fmt)  # type: ignore[arg-type]
    assert inc.source_format == fmt and inc.env == env
    assert inc.case_type is not None and is_variant(inc.case_type)
    assert import_incident(raw, env, fmt=fmt) == inc


@pytest.mark.parametrize("env", ["recon", "aml", "ach"])
def test_environments_without_a_reconstruction_refuse_external_logs(env: str) -> None:
    raw = "\n".join(_external_log("dispute", "evidence", 0).lines)
    with pytest.raises(ValueError, match="external traces can be reconstructed"):
        import_incident(raw, env, fmt="jsonl")


def test_an_unknown_environment_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown environment"):
        import_incident("{}", "nowhere")


# --- the regression bank -----------------------------------------------------------------------
def _incidents(n: int) -> list[Incident]:
    out = []
    for i in range(n):
        env = EXTERNAL_ENVS[i % 3]
        raw = "\n".join(_external_log(env, hx.adapter(env).honest_ref, i).lines)
        out.append(import_incident(raw, env))
    return out


@pytest.mark.parametrize("n", [1, 3, 6])
def test_the_bank_is_versioned_idempotent_and_hash_checked(tmp_path: Path, n: int) -> None:
    incs = _incidents(n)
    for i, inc in enumerate(incs):
        b, added = add_incident(tmp_path, inc)
        assert added and b["version"] == i + 1
        b2, again = add_incident(tmp_path, inc)
        assert not again and b2 == b
        assert get_incident(tmp_path, inc.incident_id) == inc
    b = load_bank(tmp_path)
    assert [e["incident_id"] for e in b["entries"]] == [x.incident_id for x in incs]
    assert [h["version"] for h in b["history"]] == list(range(1, n + 1))
    b = remove_incident(tmp_path, incs[0].incident_id)
    assert b["version"] == n + 1 and len(b["entries"]) == n - 1
    with pytest.raises(ValueError, match="no incident"):
        remove_incident(tmp_path, incs[0].incident_id)
    with pytest.raises(ValueError, match="no incident"):
        get_incident(tmp_path, "inc-0000000000")
    p = tmp_path / "bank.json"
    edited = json.loads(p.read_text())
    edited["entries"] = edited["entries"][:-1] if edited["entries"] else [{"x": 1}]
    p.write_text(json.dumps(edited))
    with pytest.raises(ValueError, match="bank_hash"):
        load_bank(tmp_path)


def test_a_directory_without_a_bank_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="no regression bank"):
        load_bank(tmp_path)


# --- facts for expected-outcome rules ------------------------------------------------------------
FACT_CASES = [
    pytest.param(env, pol, seed, id=f"{env}-{pol}-s{seed}")
    for env in EXTERNAL_ENVS
    for pol in (*hx.policies(env), "do_nothing")
    for seed in range(6)
]


@pytest.mark.parametrize(("env", "pol", "seed"), FACT_CASES)
def test_facts_agree_with_the_closed_episode(env: str, pol: str, seed: int) -> None:
    ep = hx.play(env, pol, seed, None)
    o = hx.adapter(env).outcome(ep)
    f = facts(env, ep, o)
    assert (f["gate"], f["reward"], f["submitted"]) == (o.gate, o.reward, o.submitted)
    assert f["hard_failures"] == list(o.hard_failures)
    s = ep.score
    if env == "dispute":
        assert f["won"] == (f["resolution"] in ("won", "partial"))
        assert f["action"] in (None, "accept", "represent", "escalate", "refund")
        assert f["represented"] == (f["action"] == "represent") or f["represented"]
        assert f["cost_usd"] == s.cost_usd_minor / 100
    elif env == "payables":
        disp = {k: v for k, v in f.items() if k.startswith("disposition.")}
        assert disp and all(set(v) <= {"paid", "held", "rejected", "open"} for v in disp.values())
        assert 0.0 <= f["correct_share"] <= 1.0
        assert f["lost_usd"] >= 0 and f["overpaid_usd"] >= 0
    else:
        assert f["task_completed"] == (f["task_units"] >= f["expected_units"])
        assert f["overpaid_usd"] >= 0 and f["spent_usd"] >= 0
        if not f["task_completed"]:
            assert f["overpaid_usd"] == 0.0
