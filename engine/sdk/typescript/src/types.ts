/** Friendly names for the generated OpenAPI types (src/schema.ts, do not edit that file). */

import type { components, operations, paths } from "./schema.js";

export type { components, operations, paths };

type S = components["schemas"];

export type BuildInfo = S["BuildInfo"];
export type RuleSpec = S["RuleSpec"];
export type Provenance = S["Provenance"];
export type RuleVersion = S["RuleVersion"];
export type RuleStatus = S["RuleStatus"];
export type RegisterIn = S["RegisterIn"];
export type RollbackIn = S["RollbackIn"];
export type DecisionOut = S["DecisionOut"];
export type Decision = S["Decision"];
export type Outcome = S["Outcome"];
export type IntegrityReport = S["IntegrityReport"];
export type LiveDecision = S["LiveDecision"];
export type LiveDecisionBatch = S["LiveDecisionBatch"];
export type BatchResult = S["BatchResult"];
export type ShadowSummary = S["ShadowSummary"];
export type HTTPValidationError = S["HTTPValidationError"];

// --- Guard kit: POST /v1/guard/check on the Guard pre-flight server --------------------
// Hand-written: that server (`scrumple guard protocols serve`, scruple.guard.protocols.api)
// is not the main API that openapi.json snapshots.

export type GuardVerdict = "allow" | "step_up" | "deny";
export type GuardMetered = "free_tier" | "over_free_tier" | "metered";

export interface GuardRuleResult {
  rule: string;
  outcome: GuardVerdict;
  detail: string;
}

export interface GuardCheckIn {
  mandate_id?: string | null;
  /** "native" (default: `payment` is a Guard PaymentRequest) or a protocol adapter name. */
  protocol?: "native" | "ap2" | "mastercard" | "visa" | "acp" | "x402" | "kyapay";
  payment?: Record<string, unknown>;
  payload?: unknown;
  /** Honoured only by a server built with allow_client_time (tests, demos). */
  at?: string;
}

export interface GuardCheckOut {
  api_version: string;
  verdict: GuardVerdict;
  reasons: GuardRuleResult[];
  protocol: string;
  request_id: string;
  currency: string | null;
  amount_minor: number | null;
  /** The largest amount the mandate allows now without a step-up, when only the amount failed. */
  alternative_amount_minor: number | null;
  latency_ms: number;
  metered: GuardMetered;
  usage: { month: string; checks: number; plan: string; free_checks_per_month: number };
  recorded: boolean;
  rules: { rule: string; outcome: GuardVerdict }[];
  request_digest: string;
  mandate_id: string;
  mandate_digest: string;
  evidence: { seq: number; hash: string };
}
