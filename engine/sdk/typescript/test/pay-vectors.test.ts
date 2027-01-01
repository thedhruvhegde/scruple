import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { existsSync } from "node:fs";
import { mkdtemp, readFile, rm } from "node:fs/promises";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, it } from "node:test";
import { promisify } from "node:util";

import { check } from "./pay-check.js";

const VECTORS = new URL("../../../vectors/", import.meta.url);
const DIST = new URL("../", import.meta.url);
const NAMES = ["canonical", "decide", "receipts"];
const CHROMIUM = process.env.CHROMIUM ?? "/opt/pw-browsers/chromium";

const PAGE = `<pre id="out">nothing ran</pre><script type="module">
  const out = document.getElementById("out");
  try {
    const { check } = await import("/test/pay-check.js");
    const load = async (n) => [n, await (await fetch("/vectors/" + n + ".json")).text()];
    const files = await Promise.all(${JSON.stringify(NAMES)}.map(load));
    out.textContent = JSON.stringify(await check(Object.fromEntries(files)));
  } catch (e) { out.textContent = String(e); }
</script>`;

describe("golden vectors from Python", () => {
  it("agree in Node", async () => {
    const files = NAMES.map(async (n) => [
      n,
      await readFile(new URL(`${n}.json`, VECTORS), "utf8"),
    ]);
    const { checked, wrong } = await check(Object.fromEntries(await Promise.all(files)));
    assert.deepEqual(wrong, []);
    assert.ok(checked > 250, `only ${checked} checks ran`);
  });

  const skip = existsSync(CHROMIUM) ? false : "set CHROMIUM to a Chromium binary";
  it("agree in Chromium", { skip, timeout: 60_000 }, async () => {
    const server = createServer((req, res) => {
      const path = req.url ?? "/";
      if (path === "/") {
        res.setHeader("content-type", "text/html");
        return void res.end(PAGE);
      }
      const file = path.startsWith("/vectors/")
        ? new URL(path.slice("/vectors/".length), VECTORS)
        : new URL(`.${path}`, DIST);
      res.setHeader("content-type", path.endsWith(".js") ? "text/javascript" : "application/json");
      readFile(file).then((b) => res.end(b), () => res.writeHead(404).end());
    });
    await new Promise<void>((done) => server.listen(0, "127.0.0.1", done));
    const profile = await mkdtemp(join(tmpdir(), "scrumple-chromium-"));
    try {
      const url = `http://127.0.0.1:${(server.address() as AddressInfo).port}/`;
      const { stdout } = await promisify(execFile)(CHROMIUM, [
        "--headless", "--no-sandbox", "--disable-gpu", "--no-proxy-server",
        "--disable-background-networking", "--disable-component-update",
        `--user-data-dir=${profile}`, "--virtual-time-budget=30000", "--dump-dom", url,
      ]); // prettier-ignore
      const said = /<pre id="out">([^<]*)<\/pre>/.exec(stdout)?.[1];
      const { checked, wrong } = JSON.parse(said ?? "null") as Awaited<ReturnType<typeof check>>;
      assert.deepEqual(wrong, []);
      assert.ok(checked > 250, `only ${checked} checks ran`);
    } finally {
      server.close();
      await rm(profile, { recursive: true, force: true, maxRetries: 5 });
    }
  });
});
