/** The payment types, with the field names they have on the wire and in Python
 * (`scruple/pay/model.py`). Money is a whole number of minor units. Times are milliseconds. */

export type Int = number | bigint;
export type Value = Int | string | boolean | readonly string[];
export type Source = "principal" | "policy" | "record" | "bank" | "payee" | "message" | "agent";
export type Relation = "is" | "is_not" | "in" | "not_in" | "at_most" | "at_least" | "deny";
export type Verdict = "approve" | "hold" | "stop";
export type FindingResult = "ok" | "fail" | "conflict" | "missing" | "ignored" | "waived";

export interface Line {
  item: string;
  quantity?: number;
  unit_minor?: Int;
  text?: string;
}

/** One payment an agent wants to make. `id` names the payment, not the attempt: make it from
 * the invoice or order with `paymentId`, never from a tool call id. */
export interface Intent {
  id: string;
  agent: string;
  mandate: string;
  amount_minor: Int;
  currency: string;
  payee: string;
  account?: string;
  rail?: string;
  method?: string;
  purpose?: string;
  reference?: string;
  lines?: readonly Line[];
  plan?: string;
  extras?: readonly string[];
  category?: string;
  made_at?: number;
  facts?: Readonly<Record<string, Value>>;
  /** Decimals in `amount_minor`. Leave it out for the currency's usual number. */
  scale?: number;
}

export interface Term {
  about: string;
  relation: Relation;
  value: Value;
  source: Source;
  ref?: string;
  text?: string;
}

export interface Policy {
  id?: string;
  version?: number;
  required?: readonly string[];
  required_by_rail?: Readonly<Record<string, readonly string[]>>;
  hold_on?: readonly string[];
  on_missing?: "hold" | "stop" | "approve";
}

export interface Finding {
  about: string;
  result: FindingResult;
  source?: Source;
  ref: string;
  text: string;
  key: string;
}

export interface Decision {
  id: string;
  intent: string;
  intent_digest: string;
  verdict: Verdict;
  findings: Finding[];
  covered: string[];
  confirmed: string[];
  policy: string;
  decided_at: number;
  expires_at: number;
  suggested_minor?: Int;
}

/** What a payment provider says happened. `unknown` is a real answer: a timeout is not a
 * failure. */
export interface Outcome {
  intent: string;
  status: "pending" | "authorized" | "succeeded" | "failed" | "unknown" | "refunded" | "voided";
  amount_minor?: Int;
  currency?: string;
  account?: string;
  rail_ref?: string;
  code?: string;
  at?: number;
  raw?: Readonly<Record<string, unknown>>;
}

export interface Receipt {
  body: Readonly<Record<string, unknown>>;
  kid: string;
  signature: string;
}

/** A refused call. `code` is stable. `status` is the HTTP status, when there was one. */
export class PayError extends Error {
  override name = "PayError";
  constructor(
    readonly code: string,
    message: string,
    readonly fix?: string,
    readonly status?: number,
  ) {
    super(message);
  }
}
