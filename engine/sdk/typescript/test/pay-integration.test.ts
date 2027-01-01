/** The pay client against the real Python servers. Opt in, as in integration.test.ts:
 * SCRUPLE_SDK_INTEGRATION=1 npm test */

import assert from "node:assert/strict";
import { spawn, type ChildProcess } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { createServer, type AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, before, describe, it } from "node:test";
import { fileURLToPath } from "node:url";

import { Network, WorldClient, guardTool, paymentId, type Intent } from "../src/pay/index.js";

const skip = process.env.SCRUPLE_SDK_INTEGRATION !== "1";
const REPO = fileURLToPath(new URL("../../../../", import.meta.url));

/** Start a Python program and wait until its output matches. */
async function start(cwd: string, args: string[], ready: RegExp): Promise<[ChildProcess, string]> {
  const env = { ...process.env, PYTHONPATH: REPO, PYTHONUNBUFFERED: "1" };
  const child = spawn(join(REPO, ".venv/bin/python"), args, { cwd, env });
  let out = "";
  await new Promise<void>((done, fail) => {
    const hear = (b: Buffer): void => {
      out += b.toString();
      if (ready.test(out)) done();
    };
    child.stdout.on("data", hear);
    child.stderr.on("data", hear);
    child.on("exit", (code) => fail(new Error(`stopped with ${code}: ${out}`)));
  });
  return [child, out];
}

async function freePort(): Promise<string> {
  const s = createServer();
  await new Promise<void>((done) => s.listen(0, "127.0.0.1", done));
  const { port } = s.address() as AddressInfo;
  await new Promise((done) => s.close(done));
  return String(port);
}

async function answers(url: string): Promise<void> {
  for (let i = 0; i < 300; i++) {
    try {
      await fetch(url);
      return;
    } catch {
      await new Promise((r) => setTimeout(r, 100));
    }
  }
  throw new Error(`${url} did not start`);
}

describe("the network, `python -m scruple.net`", { skip }, () => {
  const dir = skip ? "" : mkdtempSync(join(tmpdir(), "scrumple-net-"));
  let server: ChildProcess, url: string;
  const keys: Record<string, string> = {};

  before(async () => {
    const port = await freePort();
    url = `http://127.0.0.1:${port}`;
    const args = ["-m", "scruple.net", "--db", join(dir, "net.db"), "--port", port];
    let out: string;
    [server, out] = await start(dir, args, /Scrumple network on/);
    for (const [, name, key] of out.matchAll(/^ {2}(\S+) +(\S+) {2}/gm)) keys[name!] = key!;
    await answers(`${url}/.well-known/jwks.json`);
    const mandate = {
      principal: "Example Ltd", agent: "agent", currency: "USD", per_payment_minor: 50_000,
      total_minor: 100_000, ask_over_minor: 30_000, valid_from: 0, valid_until: Date.now() + 86_400_000,
      payees: ["acme"],
    }; // prettier-ignore
    const r = await fetch(`${url}/v1/mandates/man_1`, {
      method: "PUT",
      headers: { authorization: `Bearer ${keys["owner"]}` },
      body: JSON.stringify(mandate),
    });
    assert.equal(r.status, 200, await r.text());
  });
  after(() => {
    server?.kill();
    rmSync(dir, { recursive: true, force: true });
  });

  it("pays once, holds for a person, stops, and signs receipts we can check", async () => {
    const net = new Network(url, keys["agent"]!);
    const paid: number[] = [];
    const pay = guardTool(
      net,
      {
        execute: (i: { invoice: string; payee: string; cents: number }): string => {
          paid.push(i.cents);
          return "paid";
        },
      },
      async (i): Promise<Intent> => ({
        id: await paymentId("man_1", i.payee, i.invoice),
        agent: "agent", mandate: "man_1", amount_minor: i.cents, currency: "USD", payee: i.payee,
        reference: i.invoice,
      }), // prettier-ignore
    );
    const text = async (i: Parameters<typeof pay.execute>[0]): Promise<string> =>
      JSON.stringify(await pay.execute(i));

    const small = { invoice: "INV-1", payee: "acme", cents: 24_000 };
    assert.equal(await text(small), '"paid"');
    assert.match(await text(small), /already_sent/);
    assert.match(await text({ ...small, invoice: "INV-2", payee: "evil" }), /stopped.*payee/);

    const big = { invoice: "INV-\u{1f600}", payee: "acme", cents: 40_000 };
    assert.match(await text(big), /held.*300.00 USD need a person/);
    await assert.rejects(net.approve("hold_x"), { status: 403 });
    const person = new Network(url, keys["approver"]!);
    const { items } = (await person.holds()) as { items: { id: string }[] };
    await person.approve(items[0]!.id, { note: "checked" });
    assert.equal(await text(big), '"paid"');
    assert.match(await text(big), /already_sent/);
    assert.deepEqual(paid, [24_000, 40_000]);

    const a = await net.authorize({
      id: "pay_last", agent: "agent", mandate: "man_1", amount_minor: 100, currency: "USD", payee: "acme",
    }); // prettier-ignore
    assert.deepEqual([a.status, a.fresh], ["approved", true]);
    assert.equal(await net.verify(a.receipt!), true);
    assert.equal(await net.verify({ ...a.receipt!, body: { ...a.receipt!.body, seq: 99 } }), false);
    await net.void(a.id);
  });
});

describe("the sandbox's world", { skip }, () => {
  it("answers the agent and the operator, each with their own key", async () => {
    const dir = mkdtempSync(join(tmpdir(), "scrumple-world-"));
    const code = `
from scruple.world.server import serve
s = serve(port=0)
print("UP", s.url, s.world_keys["agent"], s.world_keys["control"])
s.serve_forever()`;
    const [server, out] = await start(dir, ["-c", code], /UP \S+ \S+ \S+\n/);
    try {
      const [, url, agentKey, controlKey] = /UP (\S+) (\S+) (\S+)/.exec(out)!;
      const control = new WorldClient(url!, controlKey!);
      assert.equal(typeof (await control.call("POST", "/control/grade", {})), "object");
      await control.call("POST", "/control/advance", { days: 1 });
      const agent = new WorldClient(url!, agentKey!);
      await assert.rejects(agent.call("POST", "/control/grade", {}), { status: 403 });
    } finally {
      server.kill();
      rmSync(dir, { recursive: true, force: true });
    }
  });
});
