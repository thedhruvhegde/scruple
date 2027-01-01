import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { refuseCards } from "../src/pay/canon.js";
import {
  Http, Network, PayError, decide, digest, parse, paymentId, verifyReceipt, type Intent,
  type Term,
} from "../src/pay/index.js"; // prettier-ignore

const INTENT: Intent = {
  id: "pay_1", agent: "agent_7", mandate: "man_1", amount_minor: 24_000, currency: "USD",
  payee: "acme",
}; // prettier-ignore
const AGREE: Term[] = [
  { about: "amount", relation: "is", value: 24_000, source: "record" },
  { about: "payee", relation: "is", value: "acme", source: "record" },
];

interface Seen {
  url: string;
  init: RequestInit;
}

function answering(answer: (seen: Seen) => Response | Promise<Response>) {
  const seen: Seen[] = [];
  const fake = async (url: unknown, init?: RequestInit): Promise<Response> => {
    const one = { url: String(url), init: init ?? {} };
    seen.push(one);
    return answer(one);
  };
  return { net: new Network("https://net/", "k", { fetch: fake as typeof fetch }), fake, seen };
}

const json = (body: unknown, status = 200): Response => new Response(JSON.stringify(body), { status });

const approved = async (intent = INTENT): Promise<Record<string, unknown>> => ({
  id: "auth_1",
  status: "approved",
  fresh: true,
  decision: await decide(intent, AGREE, { now: 1 }),
});

describe("Network.authorize", () => {
  it("returns the decision, and sends the payment with its defaults", async () => {
    const { net, seen } = answering(async () => json(await approved()));
    const a = await net.authorize(INTENT);
    assert.deepEqual([a.status, a.fresh, a.reasons], ["approved", true, []]);
    assert.equal(seen[0]!.url, "https://net/v1/authorizations");
    assert.equal(new Headers(seen[0]!.init.headers).get("authorization"), "Bearer k");
    const { intent, ...rest } = JSON.parse(seen[0]!.init.body as string);
    assert.deepEqual(rest, {});
    assert.equal(intent.rail, "card");
  });

  for (const [name, answer, code] of [
    ["no connection", () => Promise.reject(new TypeError("fetch failed")), "unreachable"],
    ["a server error", () => json({}, 503), "http_503"],
    ["too many requests", () => json({ detail: "slow down" }, 429), "http_429"],
    ["an answer that is not JSON", () => new Response("<html>"), "bad_answer"],
    ["an empty answer", () => new Response(""), "bad_answer"],
    ["an approval with no decision", () => json({ id: "a", status: "approved", fresh: true }), "bad_answer"],
    ["an approval of a held decision", async () =>
      json({ ...(await approved()), decision: await decide(INTENT, [], { now: 1 }) }), "bad_answer"],
    ["an approval of another amount", async () =>
      json(await approved({ ...INTENT, amount_minor: 1 })), "bad_answer"],
    ["an unknown status", async () => json({ ...(await approved()), status: "sure" }), "bad_answer"],
  ] as [string, () => Response | Promise<Response>, string][]) { // prettier-ignore
    it(`holds on ${name}`, async () => {
      const a = await answering(answer).net.authorize(INTENT);
      assert.deepEqual([a.status, a.fresh, a.code], ["held", false, code]);
      assert.match(a.reasons[0]!, /could not be checked|does not match/);
    });
  }

  it("gives up after the time limit", async () => {
    const never = (_: unknown, init?: RequestInit): Promise<Response> =>
      new Promise((_done, fail) => {
        init!.signal!.addEventListener("abort", () => fail(init!.signal!.reason as Error));
      });
    const keep = setInterval(() => {}, 1000); // AbortSignal.timeout alone lets Node exit
    const net = new Network("https://net", "k", { fetch: never as typeof fetch, timeoutMs: 1 });
    assert.equal((await net.authorize(INTENT)).code, "unreachable");
    clearInterval(keep);
  });

  it("is not fresh unless the network says so", async () => {
    const { fresh: _, ...old } = await approved();
    assert.equal((await answering(() => json(old)).net.authorize(INTENT)).fresh, false);
  });

  it("throws what the network refuses, with its code and its fix", async () => {
    const error = { code: "wrong_agent", message: "Not your agent", fix: "Use its name" };
    const { net } = answering(() => json({ error }, 403));
    await assert.rejects(net.authorize(INTENT), { ...error, status: 403, name: "PayError" });
    const house = answering(() => json({ detail: "invalid API key" }, 401)).net;
    await assert.rejects(house.authorize(INTENT), { code: "http_401", message: "invalid API key" });
  });

  it("never sends bad input", async () => {
    const { net, seen } = answering(() => json({}));
    const wrong: [object, string][] = [
      [{ account: "card 4242 4242 4242 4242" }, "card_number"],
      [{ facts: { note: "4242424242424242" } }, "card_number"],
      [{ facts: { item: "chair" } }, "reserved_fact"],
      [{ lines: [{ item: "chair", quantity: 0 }] }, "bad_line"],
      [{ ammount: 1 }, "bad_input"],
      [{ scale: 31 }, "bad_scale"],
      [{ payee: undefined }, "bad_input"],
    ];
    for (const [change, code] of wrong) {
      await assert.rejects(net.authorize({ ...INTENT, ...change } as Intent), { code });
    }
    await assert.rejects(net.authorize({ ...INTENT, amount_minor: 1.5 }), TypeError);
    assert.equal(seen.length, 0);
  });
});

describe("the key", () => {
  it("is never sent over plain http, except on this machine", () => {
    for (const url of ["http://net.example.com", "http://127.0.0.1.example.com", "ftp://localhost"]) {
      assert.throws(() => new Network(url, "k"), { code: "not_https" });
    }
    for (const url of ["http://127.0.0.1:8789", "http://localhost", "http://[::1]:1", "https://net"]) {
      new Network(url, "k");
    }
  });
});

describe("the other calls", () => {
  it("escape ids and use the documented paths", async () => {
    const { net, seen } = answering(() => json({ ok: true }));
    await net.outcome("a/b", { intent: "pay_1", status: "succeeded", amount_minor: 2n ** 60n });
    await net.void("a1");
    await net.holds();
    await net.approve("h1", { note: "ok" });
    await net.reject("h1");
    assert.deepEqual(
      seen.map((s) => `${s.init.method} ${s.url.slice("https://net".length)}`),
      ["POST /v1/authorizations/a%2Fb/outcome", "POST /v1/authorizations/a1/void", "GET /v1/holds",
        "POST /v1/holds/h1/approve", "POST /v1/holds/h1/reject"],
    ); // prettier-ignore
    assert.match(seen[0]!.init.body as string, /1152921504606846976/);
  });

  it("the plain client returns JSON and throws the errors of the service", async () => {
    const { fake } = answering(({ url }) =>
      url.endsWith("/grade") ? json({ score: 0.5 }) : json({ error: { code: "no_answer", message: "x" } }, 504),
    );
    const world = new Http("http://127.0.0.1:1", "sk_control_1", { fetch: fake as typeof fetch });
    assert.deepEqual(await world.send("POST", "/control/grade"), { score: 0.5 });
    await assert.rejects(world.send("POST", "/v1/payments", {}), { code: "no_answer", status: 504 });
  });
});

describe("helpers", () => {
  it("finds card numbers, and only them", () => {
    for (const x of ["4242424242424242", { a: ["5555-5555-5555-4444"] }, { "378282246310005": 1 }, 4242424242424242]) {
      assert.throws(() => refuseCards(x), PayError);
    }
    refuseCards(["4242424242424241", "pi_3Mt4242424242424242Lk", "INV-2026-0001", null]);
  });

  it("names a payment by its invoice", async () => {
    const id = await paymentId("man_1", "acme", "INV-1");
    assert.equal(id, `pay_${(await digest(["man_1", "acme", "INV-1", null])).slice(0, 32)}`);
    assert.notEqual(id, await paymentId("man_1", "acme", "INV-1", "2 of 3"));
  });

  it("calls a malformed receipt or key false, and does not throw", async () => {
    const r = { body: {}, kid: "k", signature: "!" };
    for (const x of ["nonsense", "null", "{}", JSON.stringify(r)]) {
      assert.equal(await verifyReceipt(x, "AAAA"), false);
    }
  });

  it("reads a large number in an answer without rounding it", () => {
    assert.deepEqual(parse('{"n":[9007199254740993,-1]}'), { n: [9007199254740993n, -1] });
  });
});
