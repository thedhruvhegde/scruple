/** The real `ai` package with a scripted model. The network is a small stand-in here. */

import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { generateText, isStepCount, tool, type ModelMessage } from "ai";
import { MockLanguageModelV4 } from "ai/test";
import { z } from "zod";

import {
  Network, PayError, decide, guardTool, intentDigest, parse, paymentId, toolApproval,
  type Intent, type Outcome, type Term,
} from "../src/pay/index.js"; // prettier-ignore

const invoice = z.object({ invoice: z.string(), payee: z.string(), cents: z.number().int() });
type Invoice = z.infer<typeof invoice>;
const BILL: Invoice = { invoice: "INV-1", payee: "acme", cents: 24_000 };

const toIntent = async (i: Invoice): Promise<Intent> => ({
  id: await paymentId("man_1", i.payee, i.invoice),
  agent: "agent_7", mandate: "man_1", amount_minor: i.cents, currency: "USD", payee: i.payee,
  reference: i.invoice,
}); // prettier-ignore

/** Holds 1,000.00 and above, stops payees it does not know, and lets each payment go once. */
function service() {
  const sent = new Set<string>();
  const yes = new Set<string>();
  const outcomes: Outcome[] = [];
  const on = { down: false };
  const answer = async (url: unknown, init?: RequestInit): Promise<Response> => {
    if (on.down) throw new TypeError("fetch failed");
    const body = parse(init!.body as string) as { intent: Intent } & Outcome;
    if (String(url).endsWith("/outcome")) {
      outcomes.push(body as Outcome);
      return new Response("{}");
    }
    const { intent } = body;
    const key = await intentDigest(intent);
    const terms: Term[] = [
      { about: "payee", relation: "in", value: ["acme"], source: "policy", text: "Unknown supplier" },
      { about: "amount", relation: "at_most", value: 10_000_000, source: "policy" },
    ];
    if ((intent.amount_minor as number) >= 100_000 && !yes.has(key)) {
      terms.push({ about: "approval", relation: "deny", value: true, source: "principal", text: "Over 1,000.00 USD" });
    }
    const decision = await decide(intent, terms, { now: Date.now() });
    const status = { approve: "approved", hold: "held", stop: "stopped" }[decision.verdict];
    const fresh = status === "approved" && !sent.has(key);
    if (fresh) sent.add(key);
    return new Response(JSON.stringify({ id: `auth_${intent.id}`, status, fresh, decision, hold: { id: "hold_1" } }));
  };
  const approve = async (i: Invoice): Promise<unknown> => yes.add(await intentDigest(await toIntent(i)));
  return { net: new Network("https://net", "k", { fetch: answer as typeof fetch }), outcomes, approve, on };
}

/** A model that asks for these calls at once, then says "done". */
function model(calls: Invoice[]): MockLanguageModelV4 {
  const usage = {
    inputTokens: { total: 1, noCache: 1, cacheRead: undefined, cacheWrite: undefined },
    outputTokens: { total: 1, text: 1, reasoning: undefined },
  };
  return new MockLanguageModelV4({
    doGenerate: async ({ prompt }) => {
      const answered = prompt.at(-1)!.role === "tool";
      return {
        content: answered
          ? [{ type: "text" as const, text: "done" }]
          : calls.map((c, i) => ({
              type: "tool-call" as const, toolCallId: `call_${i}`, toolName: "pay", input: JSON.stringify(c),
            })), // prettier-ignore
        finishReason: { unified: answered ? ("stop" as const) : ("tool-calls" as const), raw: undefined },
        usage,
        warnings: [],
      };
    },
  });
}

function setup(run: (i: Invoice) => unknown = (i) => ({ paid: i.cents })) {
  const s = service();
  const paid: Invoice[] = [];
  const pay = guardTool(
    s.net,
    tool({
      description: "Pay an invoice",
      inputSchema: invoice,
      execute: async (i: Invoice) => {
        paid.push(i);
        return run(i);
      },
    }),
    toIntent,
  );
  /** What the model saw for each call. */
  const ask = async (calls: Invoice[]): Promise<any[]> => {
    const r = await generateText({ model: model(calls), tools: { pay }, prompt: "pay", stopWhen: isStepCount(3) });
    return r.steps[0]!.toolResults.map((x) => x!.output);
  };
  return { ...s, pay, paid, ask };
}

describe("guardTool in generateText", () => {
  it("pays an approved payment once and reports the outcome", async () => {
    const { ask, paid, outcomes } = setup();
    assert.deepEqual(await ask([BILL]), [{ paid: 24_000 }]);
    assert.equal(paid.length, 1);
    assert.deepEqual([outcomes[0]!.status, outcomes[0]!.amount_minor], ["succeeded", 24_000]);
  });

  it("pays one invoice once, under new call ids, later or at the same time", async () => {
    const { ask, paid } = setup();
    const seen = [...(await ask([BILL, BILL])), ...(await ask([BILL]))];
    assert.equal(paid.length, 1);
    assert.equal(seen.filter((x) => x.scrumple === "already_sent").length, 2);
  });

  it("does not run a stopped payment, and the model reads why", async () => {
    const { ask, paid } = setup();
    const [seen] = await ask([{ ...BILL, payee: "evil" }]);
    assert.equal(seen.scrumple, "stopped");
    assert.match(seen.text, /Unknown supplier/);
    assert.equal(paid.length, 0);
  });

  it("pays a held payment once after a person approves, but not with changed arguments", async () => {
    const { ask, paid, approve } = setup();
    const big = { ...BILL, cents: 100_000 };
    const [seen] = await ask([big]);
    assert.match(seen.text, /Nothing was paid yet. Over 1,000.00 USD. A person must approve hold hold_1/);
    await approve(big);
    assert.equal((await ask([{ ...big, cents: 100_001 }]))[0].scrumple, "held");
    assert.equal(paid.length, 0);
    assert.deepEqual(await ask([big]), [{ paid: 100_000 }]);
    await ask([big]);
    assert.equal(paid.length, 1);
  });

  it("pays nothing when the network is down", async () => {
    const { ask, paid, on } = setup();
    on.down = true;
    const [seen] = await ask([BILL]);
    assert.match(seen.text, /Nothing was paid yet. .*Try the same call again later/);
    assert.equal(paid.length, 0);
  });

  it("treats a tool that throws as unknown, and never pays again", async () => {
    const { ask, paid, outcomes } = setup(() => Promise.reject(new Error("socket hang up")));
    assert.match((await ask([BILL]))[0].text, /may have gone through/);
    assert.equal((await ask([BILL]))[0].scrumple, "already_sent");
    assert.equal(paid.length, 1);
    assert.equal(outcomes[0]!.status, "unknown");
  });

  it("reports a refusal before sending as failed", async () => {
    const { ask, outcomes } = setup(() => Promise.reject(new PayError("closed", "The bank is closed")));
    assert.match((await ask([BILL]))[0].text, /Nothing was paid. The bank is closed/);
    assert.equal(outcomes[0]!.status, "failed");
  });

  it("reads a streaming tool to its end before it reports", async () => {
    const { net, outcomes } = service();
    const steps: string[] = [];
    const pay = guardTool(net, {
      async *execute(_: Invoice) {
        yield "sending";
        steps.push("sent");
        yield "paid";
      },
    }, toIntent); // prettier-ignore
    assert.equal(await (pay.execute(BILL) as unknown), "paid");
    assert.deepEqual([steps, outcomes.length], [["sent"], 1]);
  });

  it("does not hand its own answers to the tool's `toModelOutput`", async () => {
    const pay = guardTool(service().net, {
      execute: (i: Invoice) => ({ cents: i.cents }),
      toModelOutput: ({ output }: { output: { cents: number } }) => ({ type: "text", value: output.cents.toFixed() }),
    }, toIntent); // prettier-ignore
    const no = await pay.execute({ ...BILL, payee: "evil" });
    assert.match(pay.toModelOutput({ output: no }).value, /not allowed/);
    assert.equal(pay.toModelOutput({ output: { cents: 5 } }).value, "5");
  });

  it("uses `outcome` to read the result, and trusts neither it nor a broken mapping", async () => {
    const { net, outcomes } = service();
    const run = { execute: (_: Invoice) => ({ state: "processing" }) };
    const read = guardTool(net, run, toIntent, (i) => ({ intent: i.id, status: "pending" }));
    assert.deepEqual(await read.execute(BILL), { state: "processing" });
    assert.equal(outcomes[0]!.status, "pending");
    const broken = guardTool(net, run, toIntent, () => { throw new Error("no such field"); }); // prettier-ignore
    assert.match(JSON.stringify(await broken.execute({ ...BILL, invoice: "INV-2" })), /may have gone through/);
    const unmapped = guardTool(net, run, () => { throw new Error("secret detail"); }); // prettier-ignore
    assert.doesNotMatch(JSON.stringify(await unmapped.execute(BILL)), /secret/);
  });
});

describe("toolApproval in generateText", () => {
  const go = (s: ReturnType<typeof setup>, calls: Invoice[], messages?: ModelMessage[]) =>
    generateText({
      model: model(calls),
      tools: { pay: s.pay },
      toolApproval: toolApproval(s.net, "pay", toIntent),
      messages: messages ?? [{ role: "user", content: "pay" }],
      stopWhen: isStepCount(3),
    });

  it("approves and pays once", async () => {
    const s = setup();
    await go(s, [BILL, BILL]);
    await go(s, [BILL]);
    assert.equal(s.paid.length, 1);
    assert.equal(s.outcomes.length, 1);
  });

  it("denies a stopped payment with the reason", async () => {
    const s = setup();
    const r = await go(s, [{ ...BILL, payee: "evil" }]);
    assert.match(JSON.stringify(r.responseMessages), /Unknown supplier/);
    assert.equal(s.paid.length, 0);
  });

  it("asks a person about a held payment; a yes in the chat alone pays nothing", async () => {
    const s = setup();
    const big = { ...BILL, cents: 100_000 };
    const first = await go(s, [big]);
    const request = first.content.find((p) => p.type === "tool-approval-request")!;
    assert.match(JSON.stringify(request), /Over 1,000.00 USD/);
    const history: ModelMessage[] = [
      { role: "user", content: "pay" },
      ...first.responseMessages,
      { role: "tool", content: [{ type: "tool-approval-response", approvalId: request.approvalId, approved: true }] },
    ];
    await go(s, [big], history);
    assert.equal(s.paid.length, 0);
    await s.approve(big);
    await go(s, [big], history);
    await go(s, [big], history);
    assert.equal(s.paid.length, 1);
  });
});
