// The site's pictures of Ledgerline, taken from the live code.  BASE=http://localhost:8765 node tools/stills.mjs OUTDIR
import { createRequire } from "node:module";
const { chromium } = createRequire(import.meta.url)("playwright");
const b = await chromium.launch(), out = process.argv[2], base = process.env.BASE || "http://localhost:8765";
const open = async (w, h, dpr, mode) => {
  const p = await b.newPage({ viewport: { width: w, height: h }, deviceScaleFactor: dpr });
  await p.goto(base + "/demo/");
  await p.evaluate(async (mode) => {
    const V = "/assets/v2";
    for (const s of ["ledgerline", "replay"]) await new Promise((r) => { const e = document.createElement("script"); e.src = V + "/" + s + ".js"; e.onload = r; document.head.append(e); });
    const d = await Promise.all(["ledgerline_1000", "replay_gptoss_1000"].map((n) => Scrumple.json(V + "/data/" + n + ".json")));
    const r = document.createElement("div"); r.className = "lx"; document.body.replaceChildren(r); document.head.insertAdjacentHTML("beforeend", "<style>.lx{border:0;border-radius:0}.lx .lx-ctl{display:none}.lx .lx-line{margin-bottom:.75rem}</style>");
    window.A = mode === "replay" ? Scrumple.mountReplay(r, d[0], d[1]) : Scrumple.mountLedgerline(r, d[0]);
    await document.fonts.ready;
  }, mode);
  return p;
};
let p = await open(1200, 1000, 1.3334, "replay");
await p.evaluate(() => A.render(A.start[29] - 0.6)); await (await p.$(".lx")).screenshot({ path: out + "/replay-still.png" });
p = await open(1200, 1000, 1.3334, "hand"); await (await p.$(".lx")).screenshot({ path: out + "/app-still.png" });
p = await open(1080, 675, 1.3334, "hand");
await p.addStyleTag({ content: ".lx{border:0;border-radius:0}.lx .lx-web{position:fixed;inset:0;background:var(--panel);z-index:9}" });
for (const [n, r] of [["inbox", { v: "inbox" }], ["bill", { v: "bill", id: "INV-248A14" }]]) {
  await p.evaluate((r) => { A.go(r); }, r);
  await p.screenshot({ path: `${out}/shot-${n}.png` });
}
await b.close();
