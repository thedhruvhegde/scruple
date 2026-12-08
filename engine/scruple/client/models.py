"""The wire models the client sends and receives: the server's own classes.

Nothing here is redefined. Each name is imported from the module the HTTP API uses,
so the client and server cannot drift apart.
"""

from __future__ import annotations

from scruple.accounts.alerts import AlertConfig, AlertConfigIn
from scruple.accounts.api import ACCOUNT_KEY_HEADER
from scruple.accounts.billing_link import AccountBilling, DesignPartnerIn
from scruple.accounts.models import (
    AccountKey,
    IngestResult,
    KeyCreated,
    KeyCreateIn,
    SigningKeysOut,
    StatementLine,
    UsageBatch,
    UsageIn,
    UsageReport,
    UsageStatement,
    VerifyIn,
    VerifyOut,
)
from scruple.accounts.plans import Meter, PlanName
from scruple.api.app import MAX_PAGE, TOTAL_COUNT, DecisionOut, RegisterIn, RollbackIn
from scruple.domain import RuleSpec
from scruple.gate.models import Decision, Outcome, Stage
from scruple.gate.shadow import BatchResult, LiveDecision, LiveDecisionBatch, ShadowSummary
from scruple.registry import Provenance, RuleStatus, RuleVersion
from scruple.service import IntegrityReport
from scruple.version import BuildInfo

__all__ = [
    "ACCOUNT_KEY_HEADER",
    "MAX_PAGE",
    "TOTAL_COUNT",
    "AccountBilling",
    "AccountKey",
    "AlertConfig",
    "AlertConfigIn",
    "BatchResult",
    "BuildInfo",
    "Decision",
    "DecisionOut",
    "DesignPartnerIn",
    "IngestResult",
    "IntegrityReport",
    "KeyCreateIn",
    "KeyCreated",
    "LiveDecision",
    "LiveDecisionBatch",
    "Meter",
    "Outcome",
    "PlanName",
    "Provenance",
    "RegisterIn",
    "RollbackIn",
    "RuleSpec",
    "RuleStatus",
    "RuleVersion",
    "ShadowSummary",
    "SigningKeysOut",
    "Stage",
    "StatementLine",
    "UsageBatch",
    "UsageIn",
    "UsageReport",
    "UsageStatement",
    "VerifyIn",
    "VerifyOut",
]
