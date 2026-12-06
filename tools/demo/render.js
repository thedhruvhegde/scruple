// Film tools/demo/scene.html, frame by frame, into assets/video/.
//   node tools/demo/render.js                 full film: 1600x1000, 24 fps, 60 s
//   node tools/demo/render.js --poster                only the poster frame
//   node tools/demo/render.js --stills 3,15,26 DIR     PNG stills of those seconds into DIR
// Needs playwright (chromium) and ffmpeg (FFMPEG=/path/to/ffmpeg to override).
// Writes scrumple-film.mp4 (H.264, no audio, faststart), scrumple-film.webm (VP9), and
// scrumple-film.jpg (the poster, the frame at POSTER seconds).
const { chromium } = require("playwright");
const { execFileSync } = require("child_process");
const fs = require("fs"), path = require("path"), os = require("os");

const ROOT = path.resolve(__dirname, "..", ".."), OUT = path.join(ROOT, "assets", "video");
const FPS = 24, W = 1600, H = 1000, POSTER = 38.6, FFMPEG = process.env.FFMPEG || "ffmpeg";

(async () => {
  const si = process.argv.indexOf("--stills");
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: W, height: H }, deviceScaleFactor: 1 });
  await page.goto("file://" + path.join(__dirname, "scene.html") + "?rec=1", { waitUntil: "load" });
  await page.evaluate(() => window.ready);
  if (si > 0) {
    const dir = process.argv[si + 2] || os.tmpdir();
    for (const t of process.argv[si + 1].split(",").map(Number)) {
      await page.evaluate((x) => window.render(x), t);
      await page.screenshot({ path: path.join(dir, `still-${t}.png`) });
    }
    await browser.close();
    return;
  }
  if (process.argv.includes("--poster")) {
    await page.evaluate((t) => window.render(t), POSTER);
    await page.screenshot({ path: path.join(OUT, "scrumple-film.jpg"), type: "jpeg", quality: 84 });
    await browser.close();
    return;
  }
  const dur = await page.evaluate(() => window.DURATION);
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "film-"));
  const n = Math.round(dur * FPS);
  for (let i = 0; i < n; i++) {
    await page.evaluate((t) => window.render(t), i / FPS);
    await page.screenshot({ path: path.join(dir, `f${String(i).padStart(5, "0")}.png`) });
    if (i % 240 === 0) console.log(`frame ${i}/${n}`);
  }
  fs.mkdirSync(OUT, { recursive: true });
  await page.evaluate((t) => window.render(t), POSTER);
  await page.screenshot({ path: path.join(OUT, "scrumple-film.jpg"), type: "jpeg", quality: 84 });
  await browser.close();
  const inp = ["-y", "-hide_banner", "-loglevel", "error", "-framerate", String(FPS), "-i", path.join(dir, "f%05d.png")];
  execFileSync(FFMPEG, [...inp, "-an", "-c:v", "libx264", "-preset", "slow", "-crf", "21", "-tune", "animation", "-pix_fmt", "yuv420p", "-movflags", "+faststart", path.join(OUT, "scrumple-film.mp4")]);
  execFileSync(FFMPEG, [...inp, "-an", "-c:v", "libvpx-vp9", "-b:v", "0", "-crf", "33", "-row-mt", "1", "-deadline", "good", "-cpu-used", "2", "-pix_fmt", "yuv420p", path.join(OUT, "scrumple-film.webm")]);
  fs.rmSync(dir, { recursive: true, force: true });
  for (const f of ["scrumple-film.mp4", "scrumple-film.webm", "scrumple-film.jpg"]) console.log(f, (fs.statSync(path.join(OUT, f)).size / 1048576).toFixed(2) + " MB");
})();
