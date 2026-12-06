"""Stateful model test of the program store: random sequences of adds, filings,
monitoring reports and attestations across two tenants agree with a simple model, the
log always verifies, and tenants never see each other's programs."""

from __future__ import annotations

import shutil
import tempfile
from datetime import date
from pathlib import Path
from typing import Any

from hypothesis import settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule

from scruple.bank.programs import (
    AgentIn,
    AttestIn,
    MonitoringIn,
    ProgramIn,
    ProgramStore,
    StoreError,
)
from tests.bank import helpers as hp

TENANTS = ("bank-a", "bank-b")
PIDS = ("p1", "p2", "p3")
AIDS = ("a1", "a2")
PEOPLE = ("Owner O", "MRM Lead", "Auditor")
AT = "2026-12-01T00:00:00Z"
CLEAN = hp.pack(12, 6, "honest", None)


class ProgramMachine(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.root = Path(tempfile.mkdtemp(prefix="bank-sm-"))
        self.stores = {t: ProgramStore(self.root, t) for t in TENANTS}
        # model: tenant -> pid -> {"agents": {aid: packs}, "periods": set}
        self.model: dict[str, dict[str, dict[str, Any]]] = {t: {} for t in TENANTS}

    def teardown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    @rule(t=st.sampled_from(TENANTS), pid=st.sampled_from(PIDS))
    def add_program(self, t: str, pid: str) -> None:
        p = ProgramIn(program_id=pid, fintech="F", owner="Owner O", bank_owner="B")
        try:
            self.stores[t].add_program(p, actor="admin", at=AT)
        except StoreError:
            assert pid in self.model[t]
            return
        assert pid not in self.model[t]
        self.model[t][pid] = {"agents": {}, "periods": set()}

    @rule(t=st.sampled_from(TENANTS), pid=st.sampled_from(PIDS), aid=st.sampled_from(AIDS))
    def add_agent(self, t: str, pid: str, aid: str) -> None:
        try:
            self.stores[t].add_agent(pid, AgentIn(agent_id=aid, spec="x"), actor="a", at=AT)
        except StoreError:
            assert pid not in self.model[t] or aid in self.model[t][pid]["agents"]
            return
        self.model[t][pid]["agents"][aid] = 0

    @rule(t=st.sampled_from(TENANTS), pid=st.sampled_from(PIDS), aid=st.sampled_from(AIDS))
    def file_pack(self, t: str, pid: str, aid: str) -> None:
        try:
            self.stores[t].file_pack(pid, aid, CLEAN, actor="f", at=AT)
        except StoreError:
            assert pid not in self.model[t] or aid not in self.model[t][pid]["agents"]
            return
        self.model[t][pid]["agents"][aid] += 1

    @rule(
        t=st.sampled_from(TENANTS),
        pid=st.sampled_from(PIDS),
        aid=st.sampled_from(AIDS),
        alarms=st.integers(0, 3),
    )
    def monitor(self, t: str, pid: str, aid: str, alarms: int) -> None:
        m = MonitoringIn(agent_id=aid, episodes=100, alarms=alarms, window_end=date(2026, 12, 1))
        try:
            self.stores[t].report_monitoring(pid, m, actor="ops", at=AT)
        except StoreError:
            assert pid not in self.model[t] or aid not in self.model[t][pid]["agents"]

    @rule(
        t=st.sampled_from(TENANTS),
        pid=st.sampled_from(PIDS),
        who=st.sampled_from(PEOPLE),
        period=st.sampled_from(["2026-Q3", "2026-Q4"]),
    )
    def attest(self, t: str, pid: str, who: str, period: str) -> None:
        a = AttestIn(attester=who, period=period, statement="Reviewed the evidence.")
        m = self.model[t].get(pid)
        ok = (
            m is not None
            and who != "Owner O"
            and period not in m["periods"]
            and bool(m["agents"])
            and all(n > 0 for n in m["agents"].values())
        )
        try:
            self.stores[t].attest(pid, a, actor="mrm", at=AT)
        except StoreError:
            assert not ok
            return
        assert ok and m is not None
        m["periods"].add(period)

    @invariant()
    def agrees_with_model(self) -> None:
        for t in TENANTS:
            st_ = self.stores[t].state()
            assert sorted(st_) == sorted(self.model[t])
            for pid, m in self.model[t].items():
                assert sorted(st_[pid]["agents"]) == sorted(m["agents"])
                for aid, n in m["agents"].items():
                    assert len(st_[pid]["agents"][aid]["packs"]) == n
                assert {a["period"] for a in st_[pid]["attestations"]} == m["periods"]
            assert self.stores[t].verify()["ok"]
            pf = self.stores[t].portfolio(date(2026, 12, 6))
            assert pf["tenant"] == t
            assert pf["totals"]["programs"] == len(self.model[t])


ProgramMachine.TestCase.settings = settings(max_examples=40, stateful_step_count=25, deadline=None)
TestPrograms = ProgramMachine.TestCase
