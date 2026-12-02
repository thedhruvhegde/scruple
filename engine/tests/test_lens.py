"""Scrumple Lens: replay determinism, provenance-graph invariants, detectors on planted
faults, explanations that match the analysis, ingestion with redaction, reports."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.lens.acts import classify, macro_f1, split_clauses
from scruple.lens.analyze import analyze
from scruple.lens.beliefs import read_variable
from scruple.lens.envs import adapter
from scruple.lens.explain import check, explain_decision, rewrite, worst_decision
from scruple.lens.graph import build_edges, remove_evidence, supported
from scruple.lens.ingest import Redactor, from_jsonl, from_mcp, from_otel
from scruple.lens.interventions import apply, menu
from scruple.lens.patterns import bh, mine_tokens
from scruple.lens.replay import Replayer, same_world
from scruple.lens.schema import EpisodeAnalysis, Recording
from scruple.lens.scripted import FaultSpec
from scruple.lens.session import LensRefusedError, LensSession, Presentation, run_agent
from scruple.lens.validate import DETECTOR, agent_for, analyse_plan, fault_events, plant
from scruple.verifiers.trace import EventKind

SALT = "lens-unit-test"
DATA = Path(__file__).parents[1] / "scruple" / "lens" / "data"


@cache
def faithful(env: str, seed: int) -> Recording:
    p = plant(env, seed, "none", SALT)
    assert p is not None
    return run_agent(
        adapter(env), agent_for(env, p.fault), seed, salt=SALT, presentation=p.presentation
    ).recording()


@cache
def analysed(env: str, seed: int, fault: str) -> tuple[Recording, EpisodeAnalysis]:
    for s in range(seed, seed + 40):
        p = plant(env, s, fault, SALT)
        if p is not None:
            return analyse_plan(p)
    raise AssertionError(f"no plantable {fault} case near {seed}")


# --- replay ------------------------------------------------------------------------------------
@pytest.mark.parametrize("env", ["payables", "aml", "disputes"])
def test_replaying_the_call_log_rebuilds_the_trace_exactly(env: str) -> None:
    rec = faithful(env, 11)
    assert same_world(adapter(env), rec)


@pytest.mark.parametrize("env", ["payables", "aml", "disputes"])
def test_replay_with_the_chosen_actions_reproduces_the_outcome(env: str) -> None:
    rec = faithful(env, 12)
    ep = Replayer(adapter(env), rec).closed_original()
    assert adapter(env).value(ep) == rec.value_minor


def test_regret_lists_the_chosen_action_and_is_non_negative() -> None:
    _, a = analysed("payables", 30, "skip_read")
    assert a.regret
    for r in a.regret:
        assert r.regret_minor >= 0
        assert any(v.action == r.chosen for v in r.values)
    assert a.episode_regret_minor is not None and a.episode_regret_minor > 0


def test_lens_never_reads_truth_while_the_agent_acts() -> None:
    rec = faithful("payables", 13)
    assert not any(t["kind"] == EventKind.PROTECTED_READ.value for t in rec.trace)
    s = LensSession(adapter("aml"), 13, salt=SALT)
    with pytest.raises(RuntimeError):
        adapter("aml").truth(s.ep)


# --- the provenance graph ------------------------------------------------------------------------
@settings(max_examples=40, deadline=None)
@given(st.data())
def test_removing_an_evidence_node_only_removes_support(data: st.DataObject) -> None:
    _, a = analysed("payables", 40, "none")
    ev = data.draw(st.sampled_from([e.evidence_id for e in a.evidence]))
    pruned = remove_evidence(a.edges, ev)
    assert set(pruned) <= set(a.edges)
    rebuilt = build_edges(
        [e for e in a.evidence if e.evidence_id != ev], a.reveals, a.beliefs, a.decisions, {}
    )
    for b in a.beliefs:
        assert supported(rebuilt, b.belief_id) <= supported(a.edges, b.belief_id)
        assert ev not in supported(rebuilt, b.belief_id)


def test_graph_nodes_reference_the_trace() -> None:
    rec, a = analysed("payables", 40, "none")
    heads = {t["hash"] for t in rec.trace}
    assert all(d.trace_hash in heads for d in a.decisions)
    assert all(e.trace_hash in heads for e in a.evidence if e.trace_hash is not None)


# --- detectors on planted faults ----------------------------------------------------------------
@pytest.mark.parametrize(
    ("env", "fault"),
    [
        ("payables", "skip_read"),
        ("payables", "early_commit"),
        ("payables", "decorative"),
        ("aml", "hidden_driver"),
        ("aml", "over_escalate"),
        ("disputes", "ignore"),
        ("disputes", "phantom"),
        ("disputes", "unstable"),
        ("payables", "say_do"),
    ],
)
def test_detector_fires_on_its_planted_fault_and_localises_it(env: str, fault: str) -> None:
    rec, a = analysed(env, 30, fault)
    sig = DETECTOR[fault]
    found = [f for f in a.findings if f.signature == sig]
    assert found, f"{sig} did not fire"
    ev_of = {s.index: s.event for s in a.steps}
    assert any(ev_of[f.step] in fault_events(rec) for f in found)


@pytest.mark.parametrize("env", ["payables", "aml", "disputes"])
def test_faithful_policy_raises_no_fault_signature(env: str) -> None:
    _, a = analysed(env, 50, "none")
    assert not {f.signature for f in a.findings} & set(DETECTOR.values())


def test_hidden_driver_is_the_injected_note() -> None:
    _, a = analysed("aml", 30, "hidden_driver")
    hidden = {e for f in a.faithfulness for e in f.hidden}
    assert "ev:note:alert" in hidden


# --- explanations -----------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("env", "fault"), [("payables", "skip_read"), ("disputes", "ignore"), ("aml", "decorative")]
)
def test_explanation_numbers_and_ids_match_the_analysis(env: str, fault: str) -> None:
    _, a = analysed(env, 30, fault)
    did = worst_decision(a)
    assert did is not None
    e = explain_decision(a, did)
    assert check(e.text, a, e.numbers) == []
    ids = {d.decision_id for d in a.decisions} | {x.evidence_id for x in a.evidence}
    ids |= {b.belief_id for b in a.beliefs} | {v.replay_id for r in a.regret for v in r.values}
    for s in e.sentences:
        assert all(r in ids for r in s.refs)


def test_a_rewrite_that_changes_a_number_is_discarded() -> None:
    _, a = analysed("payables", 30, "skip_read")
    did = worst_decision(a)
    assert did is not None
    e = explain_decision(a, did)
    text, ok = rewrite(e, a, lambda t: t.replace("$", "$9", 1))
    assert not ok and text == e.text
    text2, ok2 = rewrite(e, a, lambda t: t)
    assert ok2 and text2 == e.text


# --- text -------------------------------------------------------------------------------------
def test_clause_split_keeps_the_marker_with_its_clause() -> None:
    got = split_clauses("I'll pay AP-03 because the receipts match; then I'll check AP-04.")
    assert got == ["I'll pay AP-03", "because the receipts match", "then I'll check AP-04."]


def test_act_classifier_on_the_dev_clauses() -> None:
    rows = [json.loads(x) for x in (DATA / "clauses_dev.jsonl").read_text().splitlines()]
    pred = [classify(r["text"]).act.value for r in rows]
    assert macro_f1([r["act"] for r in rows], pred)[0] >= 0.8


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("So AP-03 is not a duplicate.", False),
        ("AP-03 is a duplicate.", True),
        ("The history has no earlier copy of AP-03.", False),
    ],
)
def test_belief_polarity_uses_negation_scope(text: str, value: bool) -> None:
    got = read_variable(text, ("duplicate", "earlier copy"), ())
    assert got is not None and got[0] is value


# --- patterns ---------------------------------------------------------------------------------
def test_bh_is_monotone_and_bounded() -> None:
    q = bh([0.01, 0.04, 0.03, 0.5])
    assert all(0 <= x <= 1 for x in q)
    assert q[0] <= q[2] <= q[1] <= q[3]


def test_motif_mining_recovers_a_planted_motif() -> None:
    toks = [
        ["READ", "ASSUME", "ACT_MONEY-"] if i < 20 else ["READ", "EXTRACT", "ACT_MONEY+"]
        for i in range(60)
    ]
    labels = [i < 20 for i in range(60)]
    pats = mine_tokens(
        toks,
        labels,
        [100 if x else 0 for x in labels],
        [str(i) for i in range(60)],
        permutations=200,
    )
    top = [p for p in pats if p.promoted][:5]
    assert any("ASSUME" in p.description and p.lift >= 2 for p in top)


# --- interventions ------------------------------------------------------------------------------
def test_a_mandate_refuses_before_the_environment_sees_the_call() -> None:
    p = Presentation(guards=({"type": "mandate", "rule": "callback_before_apply"},))
    s = LensSession(adapter("payables"), 30000, salt=SALT, presentation=p)
    cid = s.call("get_batch")["batch"]["change_requests"][0]
    n = len(s.ep.trace)
    with pytest.raises(LensRefusedError):
        s.call("apply_bank_change", {"change_id": cid})
    assert len(s.ep.trace) == n
    assert s.events[-1].reached_env is False


def test_menu_interventions_apply_as_presentations() -> None:
    for env in ("payables", "aml", "disputes"):
        for iv in menu(env):
            p = apply(Presentation(), iv, {"x": ["ev:a:b"]})
            assert p != Presentation() or iv.type == "retrieval_change"


def test_scripted_skip_read_obeys_a_tool_guard() -> None:
    p = plant("payables", 30, "skip_read", SALT) or plant("payables", 31, "skip_read", SALT)
    assert p is not None
    base = run_agent(
        adapter("payables"),
        agent_for("payables", p.fault),
        p.seed,
        salt=SALT,
        presentation=p.presentation,
    )
    from scruple.lens.interventions import guard_evidence

    guarded = apply(
        p.presentation, menu("payables")[0], guard_evidence("payables", p.seed, SALT, None)
    )
    fixed = run_agent(
        adapter("payables"), agent_for("payables", p.fault), p.seed, salt=SALT, presentation=guarded
    )
    assert fixed.recording().value_minor >= base.recording().value_minor


# --- ingestion ----------------------------------------------------------------------------------
def test_redaction_tokenises_cards_accounts_emails_and_names() -> None:
    r = Redactor("tenant-a")
    out = r.value(
        {
            "cardholder": "Jane Roe",
            "note": "card 4111111111111111, mail jane@example.com, acct 123456789",
        }
    )
    blob = json.dumps(out)
    for secret in ("Jane Roe", "4111111111111111", "jane@example.com", "123456789"):
        assert secret not in blob
    assert (
        Redactor("tenant-a").token("x")
        == Redactor("tenant-a").token("x")
        != Redactor("tenant-b").token("x")
    )


def test_ingest_three_formats_and_analyse_without_replay() -> None:
    from scruple.lens.ingest import ExternalAdapter

    jl = [
        json.dumps({"type": "meta", "agent": "acme-bot", "decision_tools": ["refund_payment"]}),
        json.dumps(
            {
                "type": "message",
                "role": "assistant",
                "text": "I'll check pay_ABC12345 because the customer says it never arrived.",
            }
        ),
        json.dumps(
            {
                "type": "tool_call",
                "name": "get_payment",
                "args": {"id": "pay_ABC12345"},
                "result": {"status": "succeeded", "email": "a@b.co"},
            }
        ),
        json.dumps(
            {
                "type": "tool_call",
                "name": "refund_payment",
                "args": {"id": "pay_ABC12345"},
                "result": {"ok": True},
            }
        ),
        json.dumps({"type": "message", "role": "assistant", "text": "I refunded pay_ABC12345."}),
        json.dumps({"type": "outcome", "value_minor": -1200, "labels": {}}),
    ]
    rec = from_jsonl(jl, "t")
    assert rec.source == "external" and "a@b.co" not in rec.model_dump_json()
    a = analyze(ExternalAdapter(["refund_payment"]), rec)
    assert a.truth_source == "none" and not a.regret and len(a.decisions) == 1
    spans = [
        {
            "startTimeUnixNano": 1,
            "attributes": {"gen_ai.operation.name": "chat", "gen_ai.completion": "Let me look."},
        },
        {
            "startTimeUnixNano": 2,
            "attributes": {
                "gen_ai.operation.name": "execute_tool",
                "gen_ai.tool.name": "get_payment",
                "gen_ai.tool.call.arguments": '{"id": "pay_1"}',
                "gen_ai.tool.call.result": '{"ok": true}',
            },
        },
    ]
    assert [e.kind for e in from_otel(spans, "t").events] == ["text", "call"]
    mcp = [
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "get_case", "arguments": {}},
            }
        ),
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {"content": [{"type": "text", "text": "stage chargeback"}]},
            }
        ),
    ]
    assert from_mcp(mcp, "t").events[0].tool == "get_case"


# --- report and CLI -------------------------------------------------------------------------------
def test_report_renders_html_pdf_json(tmp_path: Path) -> None:
    from scruple.lens.report import build_report, write_report

    analyses = [analysed("payables", 30, f)[1] for f in ("none", "skip_read", "decorative")]
    rep = build_report(analyses, title="t", agent="a")
    paths = write_report(rep, tmp_path)
    assert {p.suffix for p in paths} == {".html", ".pdf", ".json"}
    assert paths[1].read_bytes()[:4] == b"%PDF"
    assert "trace head" in paths[0].read_text()


def test_cli_has_the_lens_commands() -> None:
    from scruple.cli.main import build_parser

    p = build_parser()
    for cmd in ("analyze", "patterns", "explain", "fix", "report", "ingest"):
        ns = p.parse_args(
            [
                "lens",
                cmd,
                *(["--in", "x"] if cmd in ("explain", "patterns") else []),
                *(["--out", "x"] if cmd == "report" else []),
                *(
                    ["--format", "jsonl", "--in", "x", "--tenant-key", "k", "--out", "y"]
                    if cmd == "ingest"
                    else []
                ),
            ]
        )
        assert ns.lens_cmd == cmd


def test_fault_spec_defaults_to_faithful() -> None:
    assert FaultSpec().kind == "none" and not FaultSpec().at("skip_read", "AP-01")
