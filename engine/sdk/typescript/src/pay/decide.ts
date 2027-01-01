/** The rule of `scruple/pay/decide.py`: each fact about a payment must agree with whoever has
 * the right to decide it. `sdk/vectors/decide.json` holds both languages to the same answers. */

import { byCodePoint, digest } from "./canon.js";
import {
  PayError,
  type Decision,
  type Finding,
  type FindingResult,
  type Intent,
  type Line,
  type Policy,
  type Source,
  type Term,
  type Value,
} from "./types.js";

const OWNER: readonly Source[] = ["principal", "policy"];
const RECORD: readonly Source[] = [...OWNER, "record"];
const KNOWN: readonly Source[] = [...RECORD, "bank"];
/** Who may decide what. Anyone in KNOWN may set a fact that is not listed. */
const AUTHORITY = new Map<string, readonly Source[]>([
  ...["agent", "plan", "extras", "method", "rail", "category"].map((f) => [f, OWNER] as const),
  ...["item", "quantity", "owed"].map((f) => [f, RECORD] as const),
  ["approval", ["principal"]],
  ["account", ["record"]],
  ["already_paid", ["bank", "record"]],
]);
/** Names worked out from the payment itself, so `facts` may not state them. */
const COMPUTED = new Set([
  "id", "agent", "mandate", "amount", "amount_minor", "currency", "payee", "account", "rail",
  "method", "purpose", "reference", "lines", "item", "quantity", "plan", "extras", "category",
  "made_at", "owed",
]); // prettier-ignore
/** The relations that say what a fact should be. A block list only says what it is not. */
const CONFIRM = ["is", "in", "at_most"];
const TTL_MS = 10 * 60 * 1000;

const INTENT = {
  rail: "card", purpose: "", lines: [], plan: "once", extras: [], made_at: 0, facts: {},
}; // prettier-ignore
const LINE = { quantity: 1, text: "" };
const TERM = { ref: "", text: "" };
const POLICY: Required<Policy> = {
  id: "default",
  version: 1,
  required: ["amount", "payee"],
  required_by_rail: {
    ...Object.fromEntries(
      ["ach", "rtp", "fednow", "wire", "sepa", "stablecoin"].map((rail) => [rail, ["account"]]),
    ),
    card: [], wallet: [], credit_line: [],
  }, // prettier-ignore
  hold_on: [
    "approval", "payments", "reference", "records",
    "account_change", "similar_name", "shared_account",
  ], // prettier-ignore
  on_missing: "hold",
};

/** Add the defaults Python adds, because they are part of the digest. */
function fill<T extends object, D extends object>(
  name: string,
  given: T,
  defaults: D,
  required: readonly string[] = [],
  optional: readonly string[] = [],
): T & D {
  const set = Object.fromEntries(Object.entries(given).filter(([, v]) => v != null));
  const known = new Set([...required, ...optional, ...Object.keys(defaults)]);
  const unknown = Object.keys(given).filter((k) => !known.has(k));
  const absent = required.filter((k) => !Object.hasOwn(set, k));
  if (unknown.length > 0) {
    throw new PayError("bad_input", `${name} has unknown fields: ${unknown.join(", ")}`);
  }
  if (absent.length > 0) throw new PayError("bad_input", `${name} needs ${absent.join(", ")}`);
  return { ...defaults, ...set } as T & D;
}

export type FullIntent = Intent & Required<Pick<Intent, keyof typeof INTENT>>;

export function fullIntent(intent: Intent): FullIntent {
  const full = fill(
    "intent", intent, INTENT,
    ["id", "agent", "mandate", "amount_minor", "currency", "payee"],
    ["account", "method", "reference", "category", "scale"],
  ) as FullIntent; // prettier-ignore
  const said = Object.keys(full.facts).filter((k) => COMPUTED.has(k));
  if (said.length > 0) {
    throw new PayError(
      "reserved_fact",
      `Set ${said.sort().join(", ")} on the payment itself, not in facts`,
    );
  }
  const lines = full.lines.map((x) => fill("line", x, LINE, ["item"], ["unit_minor"]));
  if (lines.some((x) => x.quantity < 1)) {
    throw new PayError("bad_line", "Each line needs a quantity of at least 1");
  }
  if (full.scale !== undefined && !(full.scale >= 0 && full.scale <= 30)) {
    throw new PayError("bad_scale", "An amount has between 0 and 30 decimals");
  }
  return { ...full, lines };
}

/** What an approval and a receipt are tied to: not the time, nor the agent's free text. */
export async function intentDigest(intent: Intent): Promise<string> {
  return digest({ ...fullIntent(intent), made_at: 0, purpose: "" });
}

function values(i: FullIntent): Map<string, Value> {
  const v = new Map<string, Value>([
    ["amount", i.amount_minor],
    ["currency", i.currency],
    ["payee", i.payee],
    ["rail", i.rail],
    ["plan", i.plan],
    ["extras", [...i.extras].sort(byCodePoint)],
    ["agent", i.agent],
    ["made_at", i.made_at],
    ["owed", i.amount_minor],
    ...Object.entries(i.facts),
  ]);
  for (const name of ["account", "method", "reference", "category"] as const) {
    if (i[name] !== undefined) v.set(name, i[name]);
  }
  const lines = i.lines as readonly Required<Line>[];
  if (lines.length > 0) {
    const items = [...new Set(lines.map((x) => x.item))].sort(byCodePoint);
    v.set("item", items.length > 1 ? items : items[0]!);
    v.set("quantity", lines.reduce((sum, x) => sum + x.quantity, 0));
  }
  return v;
}

const isList = (x: Value): x is readonly string[] => Array.isArray(x);
const isInt = (x: Value): x is number | bigint => typeof x !== "string" && !isList(x);

/** Python's `==`: 1 and 1n are equal, and so are 1 and true. */
function same(a: Value, b: Value): boolean {
  if (isList(a) && isList(b)) return a.length === b.length && a.every((x, i) => x === b[i]);
  return isInt(a) && isInt(b) ? BigInt(a) === BigInt(b) : a === b;
}

function holds(t: Term, actual: Value): boolean {
  const want = t.value;
  switch (t.relation) {
    case "is":
      return (typeof actual === "boolean") === (typeof want === "boolean") && same(actual, want);
    case "is_not":
      return !same(actual, want);
    case "in":
      return isList(want) && want.some((x) => same(x, actual));
    case "not_in":
      return isList(want) && !want.some((x) => same(x, actual));
    case "at_most":
      return isInt(actual) && isInt(want) && actual <= want;
    case "at_least":
      return isInt(actual) && isInt(want) && actual >= want;
    case "deny":
      return false;
    default:
      throw new PayError("bad_input", `unknown relation ${String(t.relation)}`);
  }
}

/** Python's way of printing a value, because the sentence is part of the decision's id. */
function show(x: Value | undefined): string {
  if (x === undefined) return "None";
  if (typeof x === "boolean") return x ? "True" : "False";
  if (!isList(x)) return String(x);
  return `(${x.map(repr).join(", ")}${x.length === 1 ? "," : ""})`;
}

function repr(s: string): string {
  const quote = s.includes("'") && !s.includes('"') ? '"' : "'";
  const short: Record<string, string> = { "\n": "\\n", "\r": "\\r", "\t": "\\t", "\\": "\\\\" };
  const one = (c: string): string => {
    if (c === quote) return `\\${c}`;
    if (short[c] !== undefined) return short[c];
    if (c === " " || !/[\p{C}\p{Z}]/u.test(c)) return c;
    const code = c.codePointAt(0)!;
    const [mark, width] = code < 0x100 ? ["x", 2] : code < 0x10000 ? ["u", 4] : ["U", 8];
    return `\\${mark}${code.toString(16).padStart(width as number, "0")}`;
  };
  return quote + Array.from(s, one).join("") + quote;
}

const words = (name: string): string => name.replaceAll("_", " ");

/** Enough of an account number to recognise it, not enough to use it. */
function mask(account: string): string {
  const signs = Array.from(account);
  return signs.length > 6 ? `****${signs.slice(-4).join("")}` : "****";
}

function say(t: Term, actual: Value | undefined): string {
  const text =
    t.text ||
    `${words(t.about)} is ${show(actual)}; ${t.source} says ${words(t.relation)} ${show(t.value)}`;
  if (t.about !== "account") return text;
  const named = [actual, ...(isList(t.value) ? t.value : [t.value])];
  const size = (x: string): number => Array.from(x).length;
  return [...new Set(named)]
    .filter((x): x is string => typeof x === "string" && x !== "")
    .sort((a, b) => size(b) - size(a))
    .reduce((said, x) => said.replaceAll(x, () => mask(x)), text);
}

const who = (t: Term): string => `${t.source} ${t.ref}`.trim();

/** Compare a payment with what is known about it. Reads no clock and no network.
 * `waived` holds the `key` of each problem a person has accepted: it lifts a hold, never a
 * stop. */
export async function decide(
  given: Intent,
  terms: Iterable<Term>,
  options: { now: number; policy?: Policy; ttlMs?: number; waived?: Iterable<string> },
): Promise<Decision> {
  const { now, ttlMs = TTL_MS } = options;
  const intent = fullIntent(given);
  const policy = fill("policy", options.policy ?? {}, POLICY) as Required<Policy>;
  const waived = new Set(options.waived);
  const facts = values(intent);
  const findings: Finding[] = [];
  const vouched = new Set<string>();
  const exact = new Set<string>();
  const stops = new Set<string>();
  const holding = new Set<string>();
  let ceiling: number | bigint | undefined;

  const note = (about: string, result: FindingResult, t?: Term, text = "", key = ""): void => {
    const source = t ? { source: t.source } : {};
    findings.push({ about, result, ...source, ref: t?.ref ?? "", text, key });
  };
  const bad = async (
    about: string, result: FindingResult, t: Term | undefined, text: string, stop: boolean,
  ): Promise<void> => { // prettier-ignore
    const other = result === "conflict" ? split.get(about) : null;
    const key = (await digest([about, result, t ?? null, other])).slice(0, 16);
    const lifted = !stop && waived.has(key);
    if (!lifted) (stop ? stops : holding).add(about);
    note(about, lifted ? "waived" : result, t, text, key);
  };

  const fits = (t: Term): boolean => {
    const x = facts.get(t.about);
    if (x === undefined) return false;
    return (t.about === "item" && isList(x) ? x : [x]).every((v) => holds(t, v));
  };
  const may = (t: Term): boolean => (AUTHORITY.get(t.about) ?? KNOWN).includes(t.source);

  const all = Array.from(terms, (raw) =>
    fill("term", raw, TERM, ["about", "relation", "value", "source"]),
  );
  // where those who may give the exact value disagree, and the payment fits one of them
  const split = new Map<string, Term>();
  for (const { about } of all) {
    const said = all.filter((t) => t.about === about && t.relation === "is" && may(t));
    if (said.some((t) => !same(t.value, said[0]!.value)) && said.some(fits)) {
      split.set(about, said[0]!);
    }
  }
  for (const t of all) {
    const { about, relation, value } = t;
    const actual = facts.get(about);
    if (!may(t)) {
      note(about, "ignored", t, say(t, actual));
      continue;
    }
    const other = relation === "is" ? split.get(about) : undefined;
    if (other !== undefined) {
      if (!same(other.value, value)) {
        const text = `${who(other)} and ${who(t)} disagree about the ${words(about)}`;
        await bad(about, "conflict", t, text, false);
      }
      continue;
    }
    if (CONFIRM.includes(relation)) vouched.add(about);
    if ((about === "amount" || about === "owed") && ["is", "at_most", "deny"].includes(relation)) {
      const most = relation === "deny" ? 0 : value; // no amount gets past an objection
      if (isInt(most) && (ceiling === undefined || most < ceiling)) ceiling = most;
    }
    if (actual === undefined && relation !== "deny") {
      await bad(about, "missing", t, `The payment does not say its ${words(about)}`, false);
    } else if (fits(t)) {
      note(about, "ok", t);
      if (relation === "is" || (about === "owed" && same(actual!, value))) exact.add(about);
    } else {
      await bad(about, "fail", t, say(t, actual), !policy.hold_on.includes(about));
    }
  }

  const clear = ["ok", "ignored"];
  const notSure = new Set(findings.filter((f) => !clear.includes(f.result)).map((f) => f.about));
  const byRail = policy.required_by_rail;
  const onRail = Object.hasOwn(byRail, intent.rail) ? byRail[intent.rail]! : ["account"];
  // a payment that names an account needs a word about it, or the agent could pick a rail that
  // asks no questions
  const named = intent.account === undefined ? [] : ["account"];
  for (const about of new Set([...policy.required, ...onRail, ...named])) {
    if (vouched.has(about) || notSure.has(about) || policy.on_missing === "approve") continue;
    const text = `No trusted source confirms the ${words(about)}`;
    await bad(about, "missing", undefined, text, policy.on_missing === "stop");
  }

  const intent_digest = await intentDigest(intent);
  const sure = (names: Iterable<string>): string[] =>
    [...new Set(names)].filter((n) => !notSure.has(n)).sort(byCodePoint);
  const onlyAmount =
    stops.size > 0 && holding.size === 0 && [...stops].every((s) => s === "amount" || s === "owed");
  return {
    id: `dec_${(await digest([intent_digest, findings, policy, now])).slice(0, 24)}`,
    intent: intent.id,
    intent_digest,
    verdict: stops.size > 0 ? "stop" : holding.size > 0 ? "hold" : "approve",
    findings,
    covered: sure(vouched),
    confirmed: sure(exact),
    policy: `${policy.id}@${policy.version}`,
    decided_at: now,
    expires_at: now + ttlMs,
    ...(onlyAmount && ceiling ? { suggested_minor: ceiling } : {}),
  };
}

/** The sentences a person should read: what was wrong, missing or contradicted. */
export function reasons(decision: Decision): string[] {
  return decision.findings
    .filter((f) => ["fail", "conflict", "missing"].includes(f.result))
    .map((f) => f.text);
}
