/* field.js: the fixed background of every page. Loaded by nav.js; nothing else to include.
 *
 * One canvas, fixed behind the page, holding two quiet things drawn in characters:
 *   the earth   a sphere in the site's mono, land from Natural Earth (public domain, the same
 *               1024 x 512 mask globe.js uses), lit from the upper left, with a faint graticule
 *               on the sea. It does not spin on its own: it turns as you scroll, about half a
 *               revolution over the page. It is redrawn only when the scroll position changes.
 *   payments    a few rows of ledger entries (capture, refund, chargeback, Dr / Cr, =0) drifting
 *               sideways, very faint. Near the pointer they lift a little and slow down.
 * Under reduced motion both hold still (the earth at its first angle, the rows in place).
 * The loop runs at most 30 times a second, only while the tab is visible.
 * Text never needs to be read over it: it stays under 0.5 alpha, and content sits on surfaces.
 */
(() => {
  "use strict";
  const doc = document.documentElement;
  if (!document.body || doc.classList.contains("theme-paper")) return;
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const fine = matchMedia("(hover: hover) and (pointer: fine)").matches;
  const home = doc.classList.contains("home");
  const cv = document.createElement("canvas");
  cv.className = "field"; cv.setAttribute("aria-hidden", "true");
  const ctx = cv.getContext("2d");
  if (!ctx) return;
  document.body.prepend(cv);
  doc.classList.add("lit");

  /* ---------- the land mask (run-length, base64, varint), decoded once ---------- */
  const MASK = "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";
  const TW = 1024, TH = 512, land = new Uint8Array(TW * TH);
  {
    const bin = atob(MASK);
    for (let i = 0, p = 0, cur = 0; i < bin.length; cur ^= 1) {
      let n = 0, sh = 0, b; do { b = bin.charCodeAt(i++); n |= (b & 127) << sh; sh += 7; } while (b & 128);
      land.fill(cur, p, p + n); p += n;
    }
  }

  function hash(a, b) { let h = Math.imul(a ^ 0x9e3779b9, 0x85ebca6b) ^ Math.imul(b + 0x632be5ab, 0xc2b2ae35); h ^= h >>> 15; h = Math.imul(h, 0x2c1b3c6d); h ^= h >>> 12; return (h >>> 0) / 4294967296; }
  const TAU = Math.PI * 2;

  /* inks: 0 land lit, 1 land, 2 sea, 3 graticule, 4 limb, 5 stream, 6 stream amount, 7 lifted */
  const INK = ["#C9D3C2", "#8FA79A", "#4F6890", "#3A4D72", "#8FB4F0", "#5D6C8C", "#B89B55", "#E6E3D6"];
  const RAMP = ".,:;-=+*#%";
  let DPR = 1, W = 0, H = 0, CW = 7, CH = 14, FS = 11, COLS = 0, ROWS = 0, GW = 0, GH = 0, atlas = [];
  let G = null;   // the sphere's cells
  const earthCv = document.createElement("canvas"), ex = earthCv.getContext("2d");

  function build() {
    DPR = Math.min(devicePixelRatio || 1, 2); W = innerWidth; H = innerHeight;
    FS = W < 700 ? 10 : 11;
    cv.width = Math.round(W * DPR); cv.height = Math.round(H * DPR);
    ctx.font = `400 ${FS}px "Martian Mono", ui-monospace, Menlo, monospace`;
    CW = ctx.measureText("0").width || FS * 0.62; CH = Math.round(FS * 1.36);
    COLS = Math.ceil(W / CW); ROWS = Math.ceil(H / CH);
    GW = Math.ceil(CW * DPR) + 2; GH = Math.ceil(CH * DPR);
    atlas = INK.map((c) => {
      const a = document.createElement("canvas"); a.width = GW * 95; a.height = GH;
      const x = a.getContext("2d"); x.font = `400 ${FS * DPR}px "Martian Mono", ui-monospace, Menlo, monospace`; x.textBaseline = "middle"; x.fillStyle = c;
      for (let g = 0; g < 95; g++) x.fillText(String.fromCharCode(32 + g), g * GW + 1, GH / 2);
      return a;
    });
    earthCv.width = cv.width; earthCv.height = cv.height;
    sphere();
    lastRot = NaN;
  }

  /* where the planet sits: off to the right, cut by the edge, behind the page's gutter */
  function sphere() {
    const narrow = W < 760;
    const rad = narrow ? W * 0.62 : Math.min(H * 0.5, W * 0.33);
    const gx = narrow ? W * 0.98 : W - rad * 0.62, gy = narrow ? H * 0.74 : H * 0.56;
    const tilt = 0.36, pitch = 0.32, ct = Math.cos(tilt), st = Math.sin(tilt), cp = Math.cos(pitch), sp = Math.sin(pitch);
    const L = [-0.62, 0.5, 0.6], ll = Math.hypot(...L); L[0] /= ll; L[1] /= ll; L[2] /= ll;
    const cells = [];
    const c0 = Math.max(0, Math.floor((gx - rad * 1.08) / CW)), c1 = Math.min(COLS - 1, Math.ceil((gx + rad * 1.08) / CW));
    const r0 = Math.max(0, Math.floor((gy - rad * 1.08) / CH)), r1 = Math.min(ROWS - 1, Math.ceil((gy + rad * 1.08) / CH));
    for (let r = r0; r <= r1; r++) for (let c = c0; c <= c1; c++) {
      const px = (c + 0.5) * CW, py = (r + 0.5) * CH, x = (px - gx) / rad, y = -(py - gy) / rad, d2 = x * x + y * y;
      if (d2 >= 1) {
        // the limb: a thin ring of air just past the edge, lit on the sun's side
        const d = Math.sqrt(d2);
        if (d < 1.035) { const lit = (x * L[0] + y * L[1]) / d; if (lit > -0.2) cells.push({ c, r, limb: 1, v: 0.3 + 0.5 * Math.max(0, lit) }); }
        continue;
      }
      const z = Math.sqrt(1 - d2);
      const x1 = x * ct + y * st, y1 = -x * st + y * ct;
      const y2 = y1 * cp + z * sp, z2 = -y1 * sp + z * cp;
      const lat = Math.asin(Math.max(-1, Math.min(1, y2))), lon = Math.atan2(x1, z2);
      const lam = x * L[0] + y * L[1] + z * L[2];
      cells.push({ c, r, lat, lon, lam, rim: Math.pow(1 - z, 3) });
    }
    G = { cells, gx, gy, rad };
  }

  let lastRot = NaN;
  function drawEarth(rot) {
    ex.setTransform(1, 0, 0, 1, 0, 0); ex.clearRect(0, 0, earthCv.width, earthCv.height);
    const q = INK.map(() => []);
    for (const g of G.cells) {
      if (g.limb) { q[4].push(g.c, g.r, g.v > 0.55 ? 45 : 46, g.v); continue; }
      const lon = g.lon + rot;
      const u = (((lon / TAU + 0.5) % 1) + 1) % 1, v = 0.5 - g.lat / Math.PI;
      const tx = (u * TW) | 0, ty = Math.min(TH - 1, (v * TH) | 0);
      const isLand = land[ty * TW + tx];
      const day = Math.max(0, g.lam);
      if (isLand) {
        const b = 0.18 + 0.82 * Math.pow(day, 0.8);
        const k = RAMP.charCodeAt(Math.min(RAMP.length - 1, Math.floor(b * RAMP.length * 0.98 + (hash(g.c, g.r) - 0.5) * 1.2)));
        q[b > 0.62 ? 0 : 1].push(g.c, g.r, k, 0.25 + 0.75 * b);
      } else {
        // the sea: sparse, with a graticule every 30 degrees
        const latd = g.lat * 57.2958, lond = ((lon * 57.2958) % 360 + 540) % 360 - 180;
        const onLat = Math.abs(((latd % 30) + 30) % 30 - 15) > 13.6, onLon = Math.abs(((lond % 30) + 30) % 30 - 15) > 14.1;
        if (onLat || onLon) { q[3].push(g.c, g.r, onLat && !onLon ? 45 : onLon && !onLat ? 124 : 43, 0.35 + 0.5 * day); continue; }
        if ((g.c + g.r * 2) % 3 === 0 && day > 0.05) q[2].push(g.c, g.r, day > 0.6 ? 58 : 46, 0.25 + 0.6 * day);
        else if (g.rim > 0.25) q[4].push(g.c, g.r, 46, g.rim * 0.6);
      }
    }
    for (let col = 0; col < q.length; col++) {
      const b = q[col]; if (!b.length) continue; const a = atlas[col];
      for (let i = 0; i < b.length; i += 4) {
        ex.globalAlpha = Math.min(1, b[i + 3]);
        ex.drawImage(a, (b[i + 2] - 32) * GW, 0, GW, GH, Math.round(b[i] * CW * DPR), Math.round(b[i + 1] * CH * DPR), GW, GH);
      }
    }
    ex.globalAlpha = 1;
  }

  /* ---------- payment rows ---------- */
  const KIND = [["capture", "wallet", "merchant"], ["refund", "merchant", "cardholder"], ["chargeback", "merchant", "cardholder"], ["payout", "payables", "vendor"], ["ach:return", "receiver", "originator"], ["fee", "merchant", "processor"]];
  function entry(k) {
    const K = KIND[Math.floor(hash(k, 1) * KIND.length)], amt = (5 + hash(k, 2) * 900).toFixed(2);
    return [["  je-" + (40000 + Math.floor(hash(k, 3) * 59999)) + " " + K[0] + "  Dr " + K[1] + "  Cr " + K[2] + "  ", 5], ["$" + amt, 6], ["  =0  ·", 5]];
  }
  let streams = [];
  function makeStreams() {
    const n = W < 760 ? 3 : 5, out = [];
    for (let s = 0; s < n; s++) {
      const row = Math.round((0.12 + (s / Math.max(1, n - 1)) * 0.78) * (ROWS - 1) + (hash(s, 9) - 0.5) * 3);
      const chars = [], cols = [];
      for (let k = 0; chars.length < COLS * 2.2; k++) for (const [t, c] of entry(s * 1000 + k)) for (const ch of t) { chars.push(ch.charCodeAt(0)); cols.push(c); }
      out.push({ row, chars, cols, speed: (s % 2 ? -1 : 1) * (5 + hash(s, 4) * 4), off: hash(s, 5) * chars.length * CW });
    }
    streams = out;
  }

  /* ---------- the pointer ---------- */
  const P = { x: -1e4, y: -1e4, on: false };
  if (fine && !reduce) {
    addEventListener("pointermove", (e) => { P.x = e.clientX; P.y = e.clientY; P.on = true; }, { passive: true });
    doc.addEventListener("pointerleave", () => { P.on = false; P.x = P.y = -1e4; });
  }

  /* ---------- frame ---------- */
  const scrollRot = () => {
    if (reduce) return 0.6;
    const max = Math.max(1, doc.scrollHeight - innerHeight);
    return 0.6 + (scrollY / max) * Math.PI;   // half a turn over the whole page
  };
  // phones: the earth sits under body copy, so it is fainter there
  const ALPHA = (home ? 1 : 0.7) * (innerWidth < 760 ? 0.6 : 1);
  let last = 0, prevT = 0;
  function frame(now) {
    const dt = Math.min(0.1, (now - prevT) / 1000 || 0); prevT = now;
    const rot = scrollRot();
    if (rot !== lastRot) { drawEarth(rot); lastRot = rot; }
    ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.clearRect(0, 0, cv.width, cv.height);
    ctx.globalAlpha = 0.62 * ALPHA; ctx.drawImage(earthCv, 0, 0); ctx.globalAlpha = 1;
    for (const s of streams) {
      const y = s.row * CH, near = P.on ? Math.max(0, 1 - Math.abs(P.y - (y + CH / 2)) / 70) : 0;
      if (!reduce) s.off += s.speed * dt * (1 - 0.6 * near);
      const len = s.chars.length, start = Math.floor(s.off / CW), frac = s.off / CW - start;
      for (let c = -1; c <= COLS; c++) {
        const i = ((start + c) % len + len) % len, k = s.chars[i];
        if (k === 32) continue;
        const x = (c - frac) * CW;
        let a = 0.1, col = s.cols[i];
        if (near > 0) { const d = Math.hypot(P.x - x, P.y - y - CH / 2); if (d < 110) { const f = 1 - d / 110; a += 0.3 * f * f; if (f > 0.55) col = 7; } }
        ctx.globalAlpha = a * ALPHA;
        ctx.drawImage(atlas[col], (k - 32) * GW, 0, GW, GH, Math.round(x * DPR), Math.round(y * DPR), GW, GH);
      }
    }
    ctx.globalAlpha = 1;
  }

  let raf = 0, ready = false;
  const loop = (now) => {
    raf = 0; if (document.hidden) return;
    if (now - last >= 32) { last = now; frame(now); }
    if (!reduce) raf = requestAnimationFrame(loop);
  };
  const wake = () => { if (ready && !raf) raf = requestAnimationFrame(loop); };
  document.addEventListener("visibilitychange", wake);
  if (reduce) addEventListener("scroll", wake, { passive: true });
  let rt; addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(() => { build(); makeStreams(); wake(); }, 120); });
  const go = () => { build(); makeStreams(); ready = true; wake(); };
  const fl = document.fonts && document.fonts.load ? Promise.race([document.fonts.load('400 11px "Martian Mono"'), new Promise((r) => setTimeout(r, 1200))]) : Promise.resolve();
  fl.then(go, go);
})();
