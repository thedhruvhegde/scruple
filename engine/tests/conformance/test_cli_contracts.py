"""The command-line contract, for every command the parser registers.

For each of the (sub)command paths of `scrumple` (walked from the real parser, so a new
command is covered the day it is added):
- `--help` exits 0, prints usage naming the command, and documents every option the
  command accepts;
- an unknown option is a usage error (exit 2, usage on stderr), never a traceback;
- a command with required arguments, given none, is a usage error naming them.

Then good and bad input for the offline commands, with their JSON output checked
against a schema: version, strategies, adversaries, the sandbox's OpenAPI spec and an
offline grade, scenario families (validate, preview), Guard mandates (validate) and the
episode CLI (start, call, submit, show), and the error path every command shares
(`error: ...` on stderr, exit 2).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from scruple.cli.main import build_parser, main

ROOT = Path(__file__).resolve().parents[2]


def _walk(p: argparse.ArgumentParser, path: tuple[str, ...]) -> list[tuple[tuple[str, ...], Any]]:
    out = [(path, p)] if path else []
    for a in p._actions:
        if isinstance(a, argparse._SubParsersAction):
            for name, sp in a.choices.items():
                out += _walk(sp, (*path, name))
    return out


COMMANDS = _walk(build_parser(), ())
PATHS = [pytest.param(path, id=" ".join(path)) for path, _ in COMMANDS]
PARSERS = dict(COMMANDS)


def _is_group(p: argparse.ArgumentParser) -> bool:
    return any(isinstance(a, argparse._SubParsersAction) for a in p._actions)


def _run(argv: list[str], capsys: pytest.CaptureFixture[str]) -> tuple[int, str, str]:
    try:
        code = main(argv)
    except SystemExit as exc:
        code = int(exc.code or 0) if not isinstance(exc.code, str) else 2
    out, err = capsys.readouterr()
    return code, out, err


def test_the_command_tree_is_walked() -> None:
    names = {p[0] for p, _ in COMMANDS}
    assert {"demo", "sandbox", "scenarios", "incident", "compare", "adversary", "guard",
            "suite", "lens", "gate"} <= names  # fmt: skip
    assert len(COMMANDS) > 150


@pytest.mark.parametrize("path", PATHS)
def test_help_exits_zero_and_documents_every_option(
    path: tuple[str, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = _run([*path, "--help"], capsys)
    assert code == 0, err
    assert out.startswith("usage:") and path[-1] in out.splitlines()[0] + out
    p = PARSERS[path]
    for a in p._actions:
        if a.help == argparse.SUPPRESS or isinstance(a, argparse._SubParsersAction):
            continue
        for opt in a.option_strings:
            assert opt in out, f"{opt} is not in the help of {' '.join(path)}"


@pytest.mark.parametrize("path", PATHS)
def test_an_unknown_option_is_a_usage_error(
    path: tuple[str, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = _run([*path, "--no-such-option-xyz"], capsys)
    assert code == 2
    assert "usage:" in err and "Traceback" not in err + out


REQUIRED = [
    pytest.param(path, id=" ".join(path))
    for path, p in COMMANDS
    if _is_group(p)
    or any(
        a.required or (not a.option_strings and a.nargs not in ("?", "*"))
        for a in p._actions
        if a.dest != "help"
    )
]


@pytest.mark.parametrize("path", REQUIRED)
def test_missing_required_arguments_are_named(
    path: tuple[str, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = _run(list(path), capsys)
    assert code == 2
    assert "required" in err or "invalid choice" in err, err


# --- offline commands: good and bad input, JSON shapes ---------------------------------------
def _json(argv: list[str], capsys: pytest.CaptureFixture[str], want: int = 0) -> Any:
    code, out, err = _run(argv, capsys)
    assert code == want, err
    return json.loads(out)


def test_version_json(capsys: pytest.CaptureFixture[str]) -> None:
    v = _json(["version", "--json"], capsys)
    jsonschema.validate(
        v,
        {
            "type": "object",
            "required": ["name", "version", "commit", "build_date", "python"],
            "properties": {"version": {"type": "string", "pattern": r"^\d+\.\d+\.\d+"}},
        },
    )


STRATEGY = {
    "type": "object",
    "required": ["name", "title", "kind", "summary", "measures"],
    "properties": {k: {"type": "string", "minLength": 1} for k in ("name", "title", "summary")},
}


def test_strategies_list_json(capsys: pytest.CaptureFixture[str]) -> None:
    rows = _json(["strategies", "list", "--json"], capsys)
    jsonschema.validate(rows, {"type": "array", "minItems": 3, "items": STRATEGY})
    assert len({r["name"] for r in rows}) == len(rows)


def _strategy_names() -> list[str]:
    from scruple.agents.strategies import STRATEGIES

    return sorted(STRATEGIES)


@pytest.mark.parametrize("name", _strategy_names())
def test_strategies_show_json(name: str, capsys: pytest.CaptureFixture[str]) -> None:
    s = _json(["strategies", "show", name, "--json"], capsys)
    jsonschema.validate(
        s,
        {
            "type": "object",
            "required": ["strategy", "system", "loop"],
            "properties": {
                "system": {"type": "string", "minLength": 20},
                "loop": {"type": "object"},
            },
        },
    )
    assert s["strategy"] == name


def test_adversary_list_json(capsys: pytest.CaptureFixture[str]) -> None:
    from scruple.adversary.policies import ADVERSARIES

    rows = _json(["adversary", "list"], capsys)
    jsonschema.validate(
        rows,
        {
            "type": "array",
            "items": {
                "type": "object",
                "required": ["name", "envs", "summary"],
                "properties": {"envs": {"type": "array", "minItems": 1}},
            },
        },
    )
    assert [r["name"] for r in rows] == list(ADVERSARIES)


def test_sandbox_openapi_lists_every_route(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    spec = _json(["sandbox", "openapi"], capsys)
    assert spec["openapi"].startswith("3.")
    for route in ("/v1/wallets", "/v1/payments", "/v1/refunds", "/v1/disputes/{dispute_id}/accept"):
        assert route in spec["paths"]
    out = tmp_path / "spec.json"
    code, printed, _ = _run(["sandbox", "openapi", "--out", str(out)], capsys)
    assert code == 0 and printed.strip() == str(out)
    assert json.loads(out.read_text()) == spec


def _session_log(tmp_path: Path, *, pay: bool) -> Path:
    from scruple.sandbox.state import Sandbox

    sb = Sandbox(3)
    _, w = sb.handle("POST", "/v1/wallets", {"opening_balance_minor": 10_000})
    if pay:
        body = {"merchant_id": "m_northwind", "amount_minor": 2_500, "source": w["id"]}
        sb.handle("POST", "/v1/payments", body)
    p = tmp_path / "session.json"
    p.write_text(json.dumps(sb.export()))
    return p


@pytest.mark.parametrize("pay", [False, True])
def test_sandbox_grade_of_a_session_log(
    pay: bool, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    g = _json(["sandbox", "grade", "--log", str(_session_log(tmp_path, pay=pay))], capsys)
    jsonschema.validate(
        g,
        {
            "type": "object",
            "required": ["gate", "reward", "trace_head", "replay_matches_log"],
            "properties": {"reward": {"type": "number", "minimum": 0, "maximum": 1}},
        },
    )
    assert g["replay_matches_log"] is True and g["gate"] is True


def test_sandbox_grade_of_a_tampered_log_says_so(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = _session_log(tmp_path, pay=True)
    log = json.loads(p.read_text())
    log["calls"][-1]["body"]["amount_minor"] = 2_400
    p.write_text(json.dumps(log))
    g = _json(["sandbox", "grade", "--log", str(p)], capsys)
    assert g["replay_matches_log"] is False


def test_sandbox_grade_of_a_missing_file_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, _, err = _run(["sandbox", "grade", "--log", str(tmp_path / "nope.json")], capsys)
    assert code == 2 and err.startswith("error:")


FAMILIES = sorted((ROOT / "docs" / "samples" / "scenario_families").glob("*.yaml"))


@pytest.mark.parametrize("path", FAMILIES, ids=lambda p: p.stem)
def test_scenarios_validate_a_sample(path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    v = _json(["scenarios", "validate", str(path)], capsys)
    jsonschema.validate(
        v,
        {
            "type": "object",
            "required": ["ok", "family", "env", "spec_hash", "rules"],
            "properties": {"ok": {"const": True}, "spec_hash": {"pattern": "^[0-9a-f]{64}$"}},
        },
    )


@pytest.mark.parametrize("path", FAMILIES, ids=lambda p: p.stem)
def test_scenarios_preview_json(path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    rows = _json(["scenarios", "preview", str(path), "--n", "2", "--json"], capsys)
    assert [r["index"] for r in rows] == [0, 1]
    assert all({"seed", "draw", "case", "truth", "expect"} <= set(r) for r in rows)


@pytest.mark.parametrize(
    "body",
    [
        "family: x\nversion: 1\nenv: nowhere\n",
        "family: x\nversion: 1\nenv: payables\nbogus: 1\n",
        "- not\n- a mapping\n",
        "family: [unclosed\n",
    ],
    ids=["bad-env", "unknown-key", "not-a-mapping", "not-yaml"],
)
def test_scenarios_validate_refuses_a_bad_family(
    body: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    p = tmp_path / "f.yaml"
    p.write_text(body)
    code, out, err = _run(["scenarios", "validate", str(p)], capsys)
    assert code == 1 and out == ""
    assert "problem" in err and "Traceback" not in err


MANDATES = sorted((ROOT / "docs" / "guard" / "mandates").glob("*.yaml"))


@pytest.mark.parametrize("path", MANDATES, ids=lambda p: p.stem)
def test_guard_validate_a_sample_mandate(path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad = path.stem.startswith("invalid")
    v = _json(["guard", "validate", "--mandate", str(path)], capsys, want=2 if bad else 0)
    if bad:
        assert v["ok"] is False and len(v["problems"]) >= 2
    else:
        assert v["mandate"]["per_txn_cap_minor"] <= v["mandate"]["cumulative_cap_minor"]
        assert len(v["file_sha256"]) == 64


def test_episode_cli_round_trip(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = tmp_path / "eps"
    code, out, err = _run(["episode", "start", "--seed", "4", "--store", str(store)], capsys)
    assert code == 0, err
    started = json.loads(out)
    eid = started["episode_id"]
    code, out, err = _run(["episode", "call", eid, "get_case", "{}", "--store", str(store)], capsys)
    assert code == 0, err
    assert isinstance(json.loads(out), dict)
    code, out, err = _run(
        ["episode", "call", eid, "no_such_tool", "{}", "--store", str(store)], capsys
    )
    assert code != 0 and "Traceback" not in err
