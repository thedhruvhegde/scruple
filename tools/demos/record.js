// Film the demos in player.html, frame by frame, into assets/demos/.
//   node tools/demos/record.js [guard,suite,gate,lens]   (from the repo root)
// Needs playwright (chromium) and ffmpeg. Each demo is rendered at 1280x720, 15 fps,
// then encoded twice: H.264 MP4 (no audio, faststart) and VP9 WebM, plus a JPEG poster
// taken from the frame where the demo's point is on screen.
const { chromium } = require("playwright");
const { execFileSync } = require("child_process");
const fs = require("fs"), path = require("path"), os = require("os");

const ROOT = path.resolve(__dirname, "..", ".."), OUT = path.join(ROOT, "assets", "demos");
const FPS = 15, FFMPEG = process.env.FFMPEG || "ffmpeg";
const POSTER_AT = { guard: 9.6, suite: 10.5, gate: 8.6, lens: 9.0 };

(async () => {
  const names = (process.argv[2] || "guard,suite,gate,lens").split(",");
  fs.mkdirSync(OUT, { recursive: true });
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1280, height: 720 }, deviceScaleFactor: 1 });
  for (const name of names) {
    const url = "file://" + path.join(__dirname, "player.html") + `?demo=${name}&rec=1`;
    await page.goto(url, { waitUntil: "networkidle" });
    await page.evaluate(() => window.ready);
    const dur = await page.evaluate(() => window.DURATION);
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), `demo-${name}-`));
    const n = Math.round(dur * FPS);
    for (let i = 0; i < n; i++) {
      await page.evaluate((t) => window.render(t), i / FPS);
      await page.screenshot({ path: path.join(dir, `f${String(i).padStart(4, "0")}.png`) });
    }
    await page.evaluate((t) => window.render(t), POSTER_AT[name] || dur - 0.5);
    await page.screenshot({ path: path.join(OUT, `${name}.jpg`), type: "jpeg", quality: 82 });
    const inp = ["-y", "-hide_banner", "-loglevel", "error", "-framerate", String(FPS), "-i", path.join(dir, "f%04d.png")];
    execFileSync(FFMPEG, [...inp, "-an", "-c:v", "libx264", "-preset", "slow", "-crf", "20", "-tune", "stillimage", "-pix_fmt", "yuv420p", "-movflags", "+faststart", path.join(OUT, `${name}.mp4`)]);
    execFileSync(FFMPEG, [...inp, "-an", "-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "34", "-row-mt", "1", "-pix_fmt", "yuv420p", path.join(OUT, `${name}.webm`)]);
    fs.rmSync(dir, { recursive: true, force: true });
    const kb = (f) => (fs.statSync(path.join(OUT, f)).size / 1024).toFixed(0) + " KB";
    console.log(name, `${dur}s`, "mp4", kb(`${name}.mp4`), "webm", kb(`${name}.webm`), "poster", kb(`${name}.jpg`));
  }
  await browser.close();
})();
