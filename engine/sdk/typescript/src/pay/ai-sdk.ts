/** Put the check in front of a payment tool in the Vercel AI SDK (`ai` 7). `guardTool` is
 * enough by itself. `toolApproval` adds the SDK's own approval request to a held payment. */

import type { Authorization, Network } from "./client.js";
import { intentDigest } from "./decide.js";
import { PayError, type Intent, type Outcome } from "./types.js";

/** What the model and your interface get when there is no tool result to show. */
export interface NoResult {
  scrumple: "held" | "stopped" | "refused" | "already_sent" | "unknown";
  text: string;
}

type ToIntent<I> = (input: I) => Intent | Promise<Intent>;
type Status = { type: "approved" } | { type: "denied" | "user-approval"; reason: string };

/** `any` where a narrower type would refuse the SDK's own generic `Tool`. */
interface ToolLike {
  execute?: (input: any, options: any) => any;
  toModelOutput?: ((options: any) => any) | undefined;
}
type InputOf<T> = T extends { execute?: (input: infer I, options: any) => any } ? I : never;

/** Approvals `toolApproval` got and `guardTool` has not used. Each may pay once. */
const waiting = new WeakMap<Network, Map<string, Authorization>>();

/** For `generateText({ toolApproval: toolApproval(network, "pay_invoice", toIntent) })`. Use it
 * with `guardTool` and the same network, which makes the payment and reports the outcome.
 * Approval in the chat is not enough for a held payment: the chat history comes from the
 * client. Approve the hold in Scrumple with a person's key, then let the call continue. */
export function toolApproval<N extends string, I>(
  network: Network,
  toolName: N,
  toIntent: ToIntent<I>,
): Record<N, (input: I) => Promise<Status>> {
  const ask = async (input: I): Promise<Status> => {
    let a: Authorization, key: string;
    try {
      const intent = await toIntent(input);
      [a, key] = [await network.authorize(intent), await intentDigest(intent)];
    } catch (e) {
      return { type: "denied", reason: refused(e).text };
    }
    const no = objection(a);
    if (no === null) {
      const ready = waiting.get(network) ?? new Map<string, Authorization>();
      waiting.set(network, ready.set(key, a));
      return { type: "approved" };
    }
    const person = no.scrumple === "held" && a.code === undefined;
    return { type: person ? "user-approval" : "denied", reason: no.text };
  };
  return { [toolName]: ask } as Record<N, typeof ask>;
}

/** The same tool, which now pays only after an approval and at most once per payment.
 * `outcome` reads your tool's result; without it, a normal return counts as paid in full. A
 * tool that throws may still have paid, so the outcome is `unknown` and nothing is retried.
 * Throw a `PayError` to say the payment was refused before it was sent. */
export function guardTool<T extends ToolLike>(
  network: Network,
  tool: T,
  toIntent: ToIntent<InputOf<T>>,
  outcome?: (intent: Intent, result: any) => Outcome,
): T {
  const { execute, toModelOutput } = tool;
  if (execute === undefined) throw new PayError("no_execute", "This tool has no execute function");

  const guarded = async (input: InputOf<T>, options: unknown): Promise<unknown> => {
    let intent: Intent, a: Authorization;
    try {
      intent = await toIntent(input);
      a = take(network, await intentDigest(intent)) ?? (await network.authorize(intent));
    } catch (e) {
      return refused(e);
    }
    const no = objection(a);
    if (no !== null) return no;

    const base = { intent: intent.id, currency: intent.currency, at: Date.now() };
    let result: unknown, said: Outcome;
    try {
      result = await last(execute.call(tool, input, options));
      const paid = { ...base, status: "succeeded", amount_minor: intent.amount_minor } as const;
      said = outcome ? outcome(intent, result) : paid;
    } catch (e) {
      const before = e instanceof PayError;
      said = { ...base, status: before ? "failed" : "unknown" };
      result = before ? refused(e) : undefined;
    }
    try {
      await network.outcome(a.id, said);
    } catch {
      // the budget stays reserved, so this is a bookkeeping gap and not a second payment
      console.warn(`scrumple: the outcome of ${a.id} (${said.status}) was not recorded`);
    }
    return said.status === "unknown" ? UNKNOWN : result;
  };
  const shown = toModelOutput && ((o: { output: unknown }) =>
    isNoResult(o.output) ? { type: "text", value: o.output.text } : toModelOutput.call(tool, o)); // prettier-ignore
  return { ...tool, execute: guarded, ...(shown ? { toModelOutput: shown } : {}) };
}

export function isNoResult(x: unknown): x is NoResult {
  return typeof x === "object" && x !== null && "scrumple" in x && "text" in x;
}

const UNKNOWN: NoResult = {
  scrumple: "unknown",
  text: "The payment may have gone through. Do not pay again. A person must check.",
};

function refused(e: unknown): NoResult {
  const why = e instanceof PayError ? e.message : "The payment could not be checked";
  return { scrumple: "refused", text: `Nothing was paid. ${why}` };
}

/** Why this answer does not allow a payment now, or null if it does. */
function objection(a: Authorization): NoResult | null {
  const why = a.reasons.join(". ");
  if (a.status === "stopped") {
    return { scrumple: "stopped", text: `Nothing was paid. This payment is not allowed: ${why}` };
  }
  if (a.status !== "approved") {
    const next =
      a.code === undefined
        ? `A person must approve hold ${a.hold?.id ?? a.id} in Scrumple. Then make the same call again.`
        : "Try the same call again later.";
    return { scrumple: "held", text: `Nothing was paid yet. ${why}. ${next}` };
  }
  if (a.fresh) return null;
  return {
    scrumple: "already_sent",
    text: "Not paid again: this payment was already sent, or may have been. Do not pay it another way.",
  };
}

function take(network: Network, key: string): Authorization | undefined {
  const a = waiting.get(network)?.get(key);
  waiting.get(network)?.delete(key);
  return a?.decision && a.decision.expires_at > Date.now() ? a : undefined;
}

/** A tool that streams runs only while it is read. Its last value is its result. */
async function last(x: unknown): Promise<unknown> {
  if (typeof x !== "object" || x === null || !(Symbol.asyncIterator in x)) return x;
  let value: unknown;
  for await (value of x as AsyncIterable<unknown>);
  return value;
}
