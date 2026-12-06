// The ASCII lockup: the mark and the wordmark set in characters, for the large footer wordmark.
//   node tools/ascii_logo.js        (needs playwright with chromium)
// Rasterises the mark (tools/mark.py geometry) and "scrumple" in Martian Mono 700 onto a grid of
// cells twice as tall as they are wide, and picks each cell's glyph from its ink coverage. Cells
// inside the brass weight are tagged so the page can colour them. Writes:
//   assets/logos/ascii/scrumple.txt     plain text, 200 columns
//   assets/logos/ascii/scrumple.html    the same, brass cells wrapped in <b>
//   assets/logos/ascii/scrumple-sm.*    84 columns, for phones
const { chromium } = require("playwright");
const fs = require("fs"), path = require("path");
const ROOT = path.resolve(__dirname, "..");
const SIZES = { scrumple: 200, "scrumple-sm": 84 };

(async () => {
  const font = "file://" + path.join(ROOT, "assets/fonts/martianmono-v6-latin-var.woff2");
  const b = await chromium.launch();
  const p = await b.newPage();
  await p.setContent(`<style>@font-face{font-family:M;font-weight:300 700;src:url("${font}")}</style><span style="font-family:M;font-weight:700">x</span>`);
  await p.evaluate(() => document.fonts.ready);
  for (const [name, COLS] of Object.entries(SIZES)) {
  const out = await p.evaluate((COLS) => {
    const sx = 8, sy = 16, W = COLS * sx;
    // layout: the mark, a gap, then the word, all on one baseline
    const cv = document.createElement("canvas"), x = cv.getContext("2d", { willReadFrequently: true });
    x.font = '700 200px M';
    const m = x.measureText("scrumple"), asc = m.actualBoundingBoxAscent, desc = m.actualBoundingBoxDescent;
    const markH = (asc + desc) * 1.18, gap = markH * 0.22, total = markH + gap + m.width, s = (W - 2 * sx) / total;
    const H = Math.ceil(((Math.max(markH, asc + desc) * s) + 2 * sy) / sy) * sy;
    cv.width = W; cv.height = H;
    const draw = (layer) => {
      x.setTransform(1, 0, 0, 1, 0, 0); x.clearRect(0, 0, W, H);
      const top = (H - markH * s) / 2, left = sx;
      // the mark, 24-unit grid scaled to markH
      const u = (markH * s) / 24;
      x.save(); x.translate(left, top); x.scale(u, u);
      x.save(); x.translate(12, 11.2); x.rotate(-6 * Math.PI / 180); x.translate(-12, -11.2);
      x.fillStyle = layer === "ink" ? "#fff" : "#000"; x.fillRect(1.5, 10.1, 21, 2.2);
      x.fillStyle = layer === "brass" ? "#fff" : "#000"; if (layer === "brass") x.fillRect(2.8, 5.3, 4.8, 4.8);
      x.restore();
      if (layer === "ink") {
        x.fillStyle = "#fff"; x.beginPath(); x.moveTo(11.25, 13.5); x.lineTo(12.75, 13.5); x.lineTo(17.5, 20.3); x.lineTo(6.5, 20.3); x.closePath(); x.fill();
        for (const gx of [4.5, 8.4, 12.3, 16.2]) x.fillRect(gx, 21.4, 3.3, 1.1);
      }
      x.restore();
      if (layer === "ink") {
        x.font = `700 ${200 * s}px M`; x.fillStyle = "#fff"; x.textBaseline = "alphabetic";
        // baseline sits on the fulcrum's base, so the word and the mark share a floor
        x.fillText("scrumple", left + (markH + gap) * s, top + (20.3 / 24) * markH * s);
      }
      return x.getImageData(0, 0, W, H).data;
    };
    const ink = draw("ink"), brass = draw("brass");
    const C = COLS, R = H / sy, RAMP = " .:-=+*#%@";
    const rows = [], html = [];
    for (let r = 0; r < R; r++) {
      let t = "", h = "";
      for (let c = 0; c < C; c++) {
        let a = 0, bsum = 0;
        for (let j = 0; j < sy; j++) for (let i = 0; i < sx; i++) { const k = ((r * sy + j) * W + c * sx + i) * 4; a += ink[k]; bsum += brass[k]; }
        const vi = a / (sx * sy * 255), vb = bsum / (sx * sy * 255), v = Math.max(vi, vb);
        const ch = v < 0.08 ? " " : RAMP[Math.min(9, 1 + Math.floor(v * 9))];
        t += ch; h += vb > vi && ch !== " " ? `<b>${ch}</b>` : ch.replace("&", "&amp;").replace("<", "&lt;");
      }
      rows.push(t.replace(/\s+$/, "")); html.push(h.replace(/\s+$/, ""));
    }
    // trim empty rows top and bottom
    while (rows.length && !rows[0].trim()) { rows.shift(); html.shift(); }
    while (rows.length && !rows[rows.length - 1].trim()) { rows.pop(); html.pop(); }
    return { txt: rows.join("\n"), html: html.join("\n").replace(/<\/b><b>/g, "") };
  }, COLS);
  const dir = path.join(ROOT, "assets/logos/ascii"); fs.mkdirSync(dir, { recursive: true });
  fs.writeFileSync(path.join(dir, name + ".txt"), out.txt + "\n");
  fs.writeFileSync(path.join(dir, name + ".html"), out.html + "\n");
  console.log(out.txt);
  }
  await b.close();
})();
