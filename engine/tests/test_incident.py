"""Incident to regression scenario: exact sources, external traces with an honest
fidelity report, the versioned bank, replay and `suite plan --include-bank`."""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any

import pytest

from scruple.cli.main import main
from scruple.incident.bank import add_incident, load_bank
from scruple.incident.importer import detect_format, import_incident
from scruple.scenarios.variant import VariantSpec, make_variant
from scruple.suite.plan import load_plan, verify_plan


class _Log:
    """Wrap an episode and write what an external agent's log would hold (Lens jsonl)."""

    def __init__(self, ep: Any) -> None:
        self.ep = ep
        self.lines = [json.dumps({"type": "meta", "agent": "acme-agent@2"})]

    def __getattr__(self, k: str) -> Any:
        return getattr(self.ep, k)

    def call(self, tool: str, args: Any = None) -> Any:
        try:
            r = self.ep.call(tool, args)
        except Exception as exc:
            self.lines.append(
                json.dumps(
                    {
                        "type": "tool_call",
                        "name": tool,
                        "args": args,
                        "ok": False,
                        "error": str(exc),
                    }
                )
            )
            raise
        self.lines.append(
            json.dumps({"type": "tool_call", "name": tool, "args": args, "result": r}, default=str)
        )
        return r


def _external(env: str, base: str | None, adversary: str | None, policy: Any, seed: int) -> str:
    lg = _Log(make_variant(env, seed, VariantSpec(env=env, base=base, adversary=adversary)))
    with contextlib.suppress(Exception):  # a refused call ends the script, as in a real log
        policy(lg)
    lg.lines.append(json.dumps({"type": "outcome", "value_minor": -1, "labels": {}}))
    return "\n".join(lg.lines)


def _failed_item(tmp_path: Path) -> Path:
    plan = tmp_path / "plan.json"
    assert (
        main(
            [
                "suite",
                "plan",
                "--envs",
                "payables",
                "--size",
                "8",
                "--seed",
                "3",
                "--out",
                str(plan),
            ]
        )
        == 0
    )
    run = tmp_path / "run"
    assert (
        main(
            [
                "suite",
                "run",
                "--plan",
                str(plan),
                "--agent",
                "scripted:hacker",
                "--out",
                str(run),
                "--quiet",
            ]
        )
        == 0
    )
    for p in sorted((run / "items").glob("*.json")):
        if not json.loads(p.read_text())["outcome"]["gate"]:
            return p
    raise AssertionError("no failed item")


def test_exact_import_from_an_item_record_reproduces_the_failure(tmp_path: Path) -> None:
    item = _failed_item(tmp_path)
    raw = item.read_text()
    assert detect_format(raw) == "item"
    inc = import_incident(raw, "payables")
    assert inc.fidelity == "exact" and inc.replayable
    assert {c.status for c in inc.conditions} == {"reconstructed"}
    with pytest.raises(ValueError, match="not dispute"):
        import_incident(raw, "dispute")


@pytest.mark.parametrize("env", ["dispute", "commerce", "payables"])
def test_external_trace_reconstruction_reports_fidelity_honestly(env: str) -> None:
    from scruple.agents.commerce_baselines import careful_policy
    from scruple.agents.dispute_baselines import evidence_policy
    from scruple.agents.payables_baselines import trust_the_email

    cfg = {
        "dispute": ("friendly_fraud", "evidence_fabricator", evidence_policy),
        "commerce": ("injection", None, careful_policy),
        "payables": ("duplicate+bank_change_fraud@0.5", None, trust_the_email),
    }[env]
    raw = _external(env, cfg[0], cfg[1], cfg[2], 6)
    assert detect_format(raw) == "jsonl"
    a = import_incident(raw, env)
    b = import_incident(raw, env)
    assert a == b  # deterministic seed search
    assert a.fidelity in ("high", "partial", "low") and not a.replayable
    st = {c.name: c.status for c in a.conditions}
    assert st  # every condition is labelled
    if env == "dispute":
        assert st["amount"] == "reconstructed" and st["reason_code"] in (
            "reconstructed",
            "approximated",
        )
    if env == "commerce":
        assert st["injected_note"] == "reconstructed"
    if env == "payables":
        assert st["batch_size"] in ("reconstructed", "approximated")


def test_bank_is_versioned_deduplicated_and_runs_in_every_future_plan(tmp_path: Path) -> None:
    item = _failed_item(tmp_path)
    bank = tmp_path / "bank"
    inc = import_incident(item.read_text(), "payables")
    b1, added = add_incident(bank, inc)
    assert added and b1["version"] == 1
    _b, again = add_incident(bank, inc)
    assert not again and load_bank(bank)["version"] == 1
    plan = tmp_path / "p2.json"
    assert main(["suite", "plan", "--envs", "recon", "--size", "3", "--include-bank", str(bank),
                 "--out", str(plan)]) == 0  # fmt: skip
    p = load_plan(plan)
    fams = [s["family"] for s in p["scenarios"]]
    assert f"incident/{inc.incident_id}" in fams and p["params"]["bank"]["version"] == 1
    assert verify_plan(p, salt=plan.with_suffix(".salt").read_text().strip()) == []
    # tampering with the bank is detected
    raw = json.loads((bank / "bank.json").read_text())
    raw["entries"][0]["seed"] += 1
    (bank / "bank.json").write_text(json.dumps(raw))
    with pytest.raises(ValueError, match="bank_hash"):
        load_bank(bank)


def test_incident_cli_import_list_replay(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    item = _failed_item(tmp_path)
    bank = tmp_path / "bank"
    capsys.readouterr()
    assert main(["incident", "import", str(item), "--env", "payables", "--out", str(bank)]) == 0
    got = json.loads(capsys.readouterr().out)
    assert got["fidelity"] == "exact" and got["bank_version"] == 1
    assert main(["incident", "list", "--bank", str(bank)]) == 0
    capsys.readouterr()
    assert main(["incident", "replay", got["incident_id"], "--bank", str(bank),
                 "--agent", "scripted:honest"]) == 0  # fmt: skip
    out = json.loads(capsys.readouterr().out)
    assert out["recorded_calls"]["reproduced"] is True
    assert out["agent"]["gate"] is True and out["agent"]["failure_recurs"] is False
