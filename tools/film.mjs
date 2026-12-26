// Films the replay one frame at a time, so every frame is exact. Needs Playwright and ffmpeg, and the site on BASE.
//   BASE=http://localhost:8765 node tools/film.mjs OUTDIR FROM_FRAME TO_FRAME
import { createRequire } from "node:module";
const { chromium } = createRequire(import.meta.url)("playwright");
const [, , out, from, to] = process.argv, FPS = 60;
const b = await chromium.launch(), p = await b.newPage({ viewport: { width: 1280, height: 720 }, deviceScaleFactor: 1.5 });
await p.goto((process.env.BASE || "http://localhost:8765") + "/demo/");
const T = await p.evaluate(async () => {
  const V = "/assets/v2";
  for (const s of ["ledgerline", "replay"]) await new Promise((r) => { const e = document.createElement("script"); e.src = V + "/" + s + ".js"; e.onload = r; document.head.append(e); });
  const d = await Promise.all(["ledgerline_1000", "replay_gptoss_1000"].map((n) => Scrumple.json(V + "/data/" + n + ".json")));
  const r = document.createElement("div"); r.className = "lx reel"; document.body.replaceChildren(r);
  window.R = Scrumple.mountReplay(r, d[0], d[1], { film: true });
  await document.fonts.ready;
  return R.T;
});
const end = Math.min(+to, Math.round(T * FPS));
if (out === "-") console.log(JSON.stringify({ T, start: await p.evaluate(() => R.start) }));
else { await p.evaluate(([n, fps]) => { for (let f = Math.max(0, n - 10 * fps); f < n; f++) R.render(f / fps); }, [+from, FPS]);
  for (let f = +from; f < end; f++) { await p.evaluate((t) => R.render(t), f / FPS); await p.screenshot({ path: `${out}/${String(f).padStart(5, "0")}.jpg`, type: "jpeg", quality: 95 }); } }
await b.close();
