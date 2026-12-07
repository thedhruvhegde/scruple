/* field.js: the fixed background of every page. Loaded by nav.js; nothing else to include.
 *
 * One canvas, fixed behind the page:
 *   the earth   globe.js's planet (a sphere ray-cast per character cell: land from Natural Earth,
 *               biomes, clouds, sun-lit terminator, city lights on the night side, a coloured
 *               atmosphere past the limb), placed on the left and partly off the edge, drawn faint.
 *               It turns as you scroll (three quarters of a revolution over the page, eased) and
 *               drifts slowly on its own. Moon, stars, meteors and satellite are left out.
 *   payments    ledger entries leave the limb on the lit side and arc out into horizontal lines
 *               that run across the page, fading as they go. Near the pointer they lift and slow.
 * Lines of text, and framed blocks (code, figures, tables, cards) as a whole, get a soft hole in the
 * field, so no glyph sits under a word; on inner pages the field is drawn at about half strength. A page can mark a
 * clear zone with data-field-clear (the home hero): nothing is drawn above that element's bottom
 * edge, and the field fades in over the 320px below it, so the planet arrives as you scroll.
 * Under reduced motion everything holds still. The globe redraws at most ~15 times a second,
 * (~5 while it only drifts), the streams ~30, and nothing runs while the tab is hidden.
 */
(() => {
  "use strict";
  const doc = document.documentElement;
  if (!document.body || doc.classList.contains("theme-paper")) return;
  const me = document.currentScript;
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const fine = matchMedia("(hover: hover) and (pointer: fine)").matches;
  const home = doc.classList.contains("home");

  function start() {
    const Globe = window.Globe;
    if (!Globe) return;
    const cv = document.createElement("canvas");
    cv.className = "field"; cv.setAttribute("aria-hidden", "true");
    const ctx = cv.getContext("2d");
    if (!ctx) return;
    document.body.prepend(cv);
    doc.classList.add("lit");

    function hash(a, b) { let h = Math.imul(a ^ 0x9e3779b9, 0x85ebca6b) ^ Math.imul(b + 0x632be5ab, 0xc2b2ae35); h ^= h >>> 15; h = Math.imul(h, 0x2c1b3c6d); h ^= h >>> 12; return (h >>> 0) / 4294967296; }
    // globe.js shades with a 33-step ramp of symbols; the background re-maps it onto a calmer ten
    const GR = " `.,-':;_~^\"!+=<>*?/\\|()[]{}#%&$@", CALM = " .,:;-=+*#%", REMAP = new Uint8Array(128).fill(0);
    for (let g = 0; g < GR.length; g++) REMAP[GR.charCodeAt(g)] = CALM.charCodeAt(Math.min(CALM.length - 1, Math.round((g / (GR.length - 1)) * (CALM.length - 1) + 0.3)));
    // the globe's colours, toned into the site palette: most of the saturation out, warmed toward
    // bone and moss, so the field reads as part of the night ground and never competes with type
    const tone = (hex) => {
      const n = parseInt(hex.slice(1), 16), r = n >> 16, g = (n >> 8) & 255, b = n & 255, l = 0.3 * r + 0.55 * g + 0.15 * b;
      const m = (c, k) => Math.round(Math.min(255, (l + (c - l) * 0.38) * k));
      return `rgb(${m(r, 1.02)},${m(g, 1.0)},${m(b, 0.88)})`;
    };
    const PAL = Globe.palette.map(tone), STREAM = ["#636052", "#CDA15A", "#ECE6D6"];   // entry (dust), amount (ochre), lifted (bone)
    const FONT = (px) => `400 ${px}px "Martian Mono", ui-monospace, Menlo, monospace`;
    let DPR = 1, W = 0, H = 0, FS = 11, CW = 7, CH = 14, GW = 0, GH = 0;
    let atlas = [], satlas = [];
    let E = null;        // the earth: grid, placement, offscreen layer
    const layer = document.createElement("canvas"), lx = layer.getContext("2d");

    function glyphs(color) {
      const a = document.createElement("canvas"); a.width = GW * 95; a.height = GH;
      const x = a.getContext("2d"); x.font = FONT(FS * DPR); x.textBaseline = "middle"; x.fillStyle = color;
      for (let g = 0; g < 95; g++) x.fillText(String.fromCharCode(32 + g), g * GW + 1, GH / 2);
      return a;
    }

    /* where the planet sits: on the left, its centre near the edge so the lit half faces the page */
    function place() {
      const narrow = W < 760;
      const rad = narrow ? W * 0.6 : Math.min(H * 0.5, W * 0.3);
      const gx = narrow ? W * 0.1 : rad * 0.5, gy = narrow ? H * 0.84 : H * 0.6;
      return { rad, gx, gy };
    }

    function build() {
      DPR = Math.min(devicePixelRatio || 1, 2); W = innerWidth; H = innerHeight;
      FS = W < 700 ? 10 : 12;
      cv.width = Math.round(W * DPR); cv.height = Math.round(H * DPR);
      ctx.font = FONT(FS);
      CW = ctx.measureText("0").width || FS * 0.62; CH = Math.round(FS * 1.36);
      GW = Math.ceil(CW * DPR) + 2; GH = Math.ceil(CH * DPR);
      atlas = []; satlas = STREAM.map(glyphs);
      // the globe's grid covers only the planet and its air, not the whole screen
      const { rad, gx, gy } = place(), side = rad * 2.8;
      const C = Math.ceil(side / CW), R = Math.ceil(side / CH), Wp = C * CW, Hp = R * CH, U = Math.min(Hp, Wp / 1.7);
      const ox = gx - Wp / 2, oy = gy - Hp / 2;
      const G = Globe.make(0, C, R, CW, CH, { gx: Wp / 2, gy: Hp / 2, rad, halo: (0.085 * rad) / U, moon: false, sat: false, meteors: false });
      layer.width = Math.ceil(Wp * DPR); layer.height = Math.ceil(Hp * DPR);
      E = { G, C, R, ox, oy, gx, gy, rad, Wp, Hp };
      texts = [...document.querySelectorAll("main h1, main h2, main h3, main h4, main p, main li, main dt, main dd, main figcaption, main summary, main caption, main .hb, main td, main th, main a, main code")]
        .filter((el) => el.childNodes.length && !el.closest(".t, .plans, .facts, pre"));
      // framed blocks (code, figures, cards, tables, forms) get one hole for their whole box
      blocks = [...document.querySelectorAll("main pre, main figure, main table, main form, main .wf, main .screen, main .plan, main .spec, main .steps, main .dgrid, main .faq, main .samples, main .close-box, main .pindex, main .tw, main .notice, main .proofbox, main .person, main .log")]
        .filter((el) => !el.parentElement.closest("pre, figure, table, form, .wf, .screen, .plan, .spec, .steps, .dgrid, .faq, .samples, .close-box, .pindex, .tw, .notice, .proofbox, .person, .log"));
      makeStreams();
      lastT = NaN;
    }

    /* ---------- soft holes around lines of text, in viewport pixels ---------- */
    let texts = [], blocks = [], boxes = [];
    function readBoxes(x0, y0, x1, y1) {
      boxes = [];
      for (const el of blocks) {
        const b = el.getBoundingClientRect();
        if (b.bottom < y0 || b.top > y1 || b.right < x0 || b.left > x1 || !b.width) continue;
        boxes.push([b.left - 4, b.top - 4, b.right + 4, b.bottom + 4]);
      }
      for (const el of texts) {
        const b = el.getBoundingClientRect();
        if (b.bottom < y0 || b.top > y1 || b.right < x0 || b.left > x1 || !b.width) continue;
        const rg = document.createRange(); rg.selectNodeContents(el);
        for (const r of rg.getClientRects()) if (r.width > 2 && r.bottom > y0 && r.top < y1) boxes.push([r.left - 6, r.top - 2, r.right + 6, r.bottom + 2]);
      }
    }
    // the holes become a mask on a viewport grid of character cells, rebuilt when the page scrolls
    const F = 30;   // the feather around each hole, wide enough that no glyph crowds a word
    let MC = 0, MR = 0, mask = null;
    function buildMask() {
      MC = Math.ceil(W / CW) + 1; MR = Math.ceil(H / CH) + 1;
      if (!mask || mask.length !== MC * MR) mask = new Float32Array(MC * MR);
      mask.fill(1);
      for (const b of boxes) {
        const c0 = Math.max(0, Math.floor((b[0] - F) / CW)), c1 = Math.min(MC - 1, Math.ceil((b[2] + F) / CW));
        const r0 = Math.max(0, Math.floor((b[1] - F) / CH)), r1 = Math.min(MR - 1, Math.ceil((b[3] + F) / CH));
        for (let r = r0; r <= r1; r++) for (let c = c0; c <= c1; c++) {
          const x = (c + 0.5) * CW, y = (r + 0.5) * CH, dx = Math.max(b[0] - x, 0, x - b[2]), dy = Math.max(b[1] - y, 0, y - b[3]);
          const d = Math.hypot(dx, dy), k = d <= 0 ? 0 : d >= F ? 1 : (d / F) * (d / F) * (3 - 2 * d / F), i = r * MC + c;
          if (k < mask[i]) mask[i] = k;
        }
      }
    }
    const clear = (x, y) => {
      if (!mask || x < 0 || y < 0) return 1;
      const c = (x / CW) | 0, r = (y / CH) | 0;
      return c < MC && r < MR ? mask[r * MC + c] : 1;
    };

    /* ---------- the earth, drawn into its own layer ---------- */
    // calm on the inner pages: the field is atmosphere there, never something to read
    const ALPHA = (home ? 0.38 : 0.1) * (innerWidth < 760 ? 0.72 : 1);
    let lastT = NaN;
    function drawEarth(t) {
      const { G, C, R, ox, oy, rad, Wp, Hp } = E;
      Globe.step(G, t);
      lx.setTransform(1, 0, 0, 1, 0, 0); lx.clearRect(0, 0, layer.width, layer.height);
      // a faint halo of air behind the characters, not a glow over them
      const cx = Wp / 2 * DPR, cy = Hp / 2 * DPR, gr = lx.createRadialGradient(cx, cy, rad * 0.9 * DPR, cx, cy, rad * 1.32 * DPR);
      gr.addColorStop(0, "rgba(141,178,198,0.04)"); gr.addColorStop(1, "rgba(141,178,198,0)");
      lx.fillStyle = gr; lx.fillRect(0, 0, layer.width, layer.height);
      const code = G.code, col = G.col, kind = G.kind;
      for (let r = 0; r < R; r++) {
        const y = oy + r * CH; if (y > H || y + CH < 0) continue;
        for (let c = 0; c < C; c++) {
          const i = r * C + c, k0 = code[i];
          if (k0 === 32 || !kind[i]) continue;   // only the planet and its air: no stars
          const k = REMAP[k0] || k0; if (k === 32) continue;
          const x = ox + c * CW; if (x > W || x + CW < 0) continue;
          const m = clear(x + CW / 2, y + CH / 2);
          if (m < 0.06) continue;
          const ci = col[i], a = atlas[ci] || (atlas[ci] = glyphs(PAL[ci]));
          lx.globalAlpha = m;
          lx.drawImage(a, (k - 32) * GW, 0, GW, GH, Math.round(c * CW * DPR), Math.round(r * CH * DPR), GW, GH);
        }
      }
      lx.globalAlpha = 1;
    }

    /* ---------- payments arcing off the limb ---------- */
    const KIND = [["capture", "wallet", "merchant"], ["refund", "merchant", "cardholder"], ["chargeback", "merchant", "cardholder"], ["payout", "payables", "vendor"], ["ach:return", "receiver", "originator"], ["fee", "merchant", "processor"]];
    function entry(k) {
      const K = KIND[Math.floor(hash(k, 1) * KIND.length)], amt = "$" + (5 + hash(k, 2) * 900).toFixed(2);
      const a = "je-" + (40000 + Math.floor(hash(k, 3) * 59999)) + " " + K[0] + " Dr " + K[1] + " Cr " + K[2] + " ", b = amt, c = " =0";
      const chars = [], cols = [];
      for (const [s, ci] of [[a, 0], [b, 1], [c, 0]]) for (const ch of s) { chars.push(ch.charCodeAt(0)); cols.push(ci); }
      return { chars, cols };
    }
    let streams = [], seq = 0;
    function launch(s, first) {
      const n = seq++, th = (hash(n, 11) - 0.5) * 1.5;   // where on the limb, radians from the right
      const r0 = E.rad * 1.04, x0 = E.gx + r0 * Math.cos(th), y0 = E.gy - r0 * Math.sin(th);
      const bend = E.rad * (0.55 + 0.5 * hash(n, 12)), L = W - x0 + 60, pts = new Float32Array(Math.ceil(L / 2) * 2 + 4);
      let x = x0, y = y0, k = 0;
      for (let d = 0; d <= L && k < pts.length - 1; d += 2) { pts[k++] = x; pts[k++] = y; const h = th * Math.exp(-d / bend); x += 2 * Math.cos(h); y -= 2 * Math.sin(h); }
      const e = entry(n);
      Object.assign(s, { pts, n: k >> 1, len: e.chars.length * CW, chars: e.chars, cols: e.cols, speed: 34 + 30 * hash(n, 13), head: first ? hash(n, 14) * (k >> 1) * 2 : 0 });
    }
    function makeStreams() {
      const n = W < 760 ? 3 : 6;
      streams = Array.from({ length: n }, () => ({}));
      streams.forEach((s) => launch(s, true));
    }
    function drawStreams(dt) {
      for (const s of streams) {
        const step = s.speed * dt;
        // pointer: lift and slow the run near it
        const hi = Math.min(s.n - 1, Math.max(0, Math.round(s.head / 2))), hx = s.pts[hi * 2], hy = s.pts[hi * 2 + 1];
        const near = P.on ? Math.max(0, 1 - Math.hypot(P.x - hx, P.y - hy) / 260) : 0;
        if (!reduce) s.head += step * (1 - 0.65 * near);
        if (s.head - s.len > s.n * 2) { launch(s, false); continue; }
        for (let i = 0; i < s.chars.length; i++) {
          const d = s.head - i * CW; if (d < 0 || d >= s.n * 2) continue;
          const k = s.chars[s.chars.length - 1 - i]; if (k === 32) continue;
          const j = Math.floor(d / 2), x = s.pts[j * 2], y = s.pts[j * 2 + 1];
          if (x < -CW || x > W || y < -CH || y > H) continue;
          const born = Math.min(1, d / (E.rad * 0.25)), age = 1 - d / (s.n * 2);
          let a = (home ? 0.2 : 0.1) * born * Math.sqrt(Math.max(0, age)), ci = s.cols[s.chars.length - 1 - i];
          if (P.on) { const q = Math.hypot(P.x - x, P.y - y); if (q < 110) { const f = 1 - q / 110; a += 0.32 * f * f; if (f > 0.55) ci = 2; } }
          a *= clear(x, y);
          if (a < 0.01) continue;
          ctx.globalAlpha = a;
          ctx.drawImage(satlas[ci], (k - 32) * GW, 0, GW, GH, Math.round((x - CW / 2) * DPR), Math.round((y - CH / 2) * DPR), GW, GH);
        }
      }
      ctx.globalAlpha = 1;
    }

    /* ---------- the pointer ---------- */
    const P = { x: -1e4, y: -1e4, on: false };
    if (fine && !reduce) {
      addEventListener("pointermove", (e) => { P.x = e.clientX; P.y = e.clientY; P.on = true; }, { passive: true });
      doc.addEventListener("pointerleave", () => { P.on = false; P.x = P.y = -1e4; });
    }

    /* ---------- time: scroll sets where the planet faces, idle drift adds a little ---------- */
    const SPAN = 36;   // seconds of globe spin over the whole page: three quarters of a turn
    const target = () => { const max = Math.max(1, doc.scrollHeight - innerHeight); return (scrollY / max) * SPAN; };
    let cur = target(), drift = 0, prev = 0, lastEarth = 0, lastScroll = -1;
    const clearEl = document.querySelector("[data-field-clear]"), FADE = 320;
    let maskY = NaN, blank = false;
    function frame(now) {
      const dt = Math.min(0.1, (now - prev) / 1000 || 0); prev = now;
      if (!reduce) { drift += dt * 0.35; cur += (target() - cur) * Math.min(1, dt * 5); }
      const t = 2 + cur + drift, sy = scrollY;
      // a clear zone: nothing is drawn above the bottom of [data-field-clear]; below it the field fades in
      const Y = clearEl ? clearEl.getBoundingClientRect().bottom : -1e4;
      if (Y !== maskY) {
        maskY = Y;
        const m = Y <= -FADE ? "none" : `linear-gradient(to bottom, transparent ${Math.round(Y)}px, #000 ${Math.round(Y + FADE)}px)`;
        cv.style.webkitMaskImage = m; cv.style.maskImage = m;
      }
      if (Y >= H) {   // the clear zone fills the screen: draw nothing, let the streams wait
        if (!blank) { ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.clearRect(0, 0, cv.width, cv.height); blank = true; }
        return;
      }
      blank = false;
      let moved = false;
      if (sy !== lastScroll) { readBoxes(0, 0, W, H); buildMask(); lastScroll = sy; moved = true; }   // text moved: new holes
      // the planet redraws ~15 times a second while it is being scrolled, ~5 while it only drifts
      const turning = Math.abs(target() - cur) > 0.02;
      if (lastT !== lastT || (now - lastEarth > (moved || turning ? 66 : 200) && Math.abs(t - lastT) > 0.004)) { drawEarth(t); lastT = t; lastEarth = now; }
      else if (moved) lastScroll = -1;   // holes changed but the planet waits: try again next frame
      ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.clearRect(0, 0, cv.width, cv.height);
      ctx.globalAlpha = ALPHA; ctx.drawImage(layer, Math.round(E.ox * DPR), Math.round(E.oy * DPR)); ctx.globalAlpha = 1;
      drawStreams(dt);
    }

    let raf = 0, last = 0;
    const loop = (now) => {
      raf = 0; if (document.hidden) return;
      if (now - last >= 32) { last = now; frame(now); }
      if (!reduce) raf = requestAnimationFrame(loop);
    };
    const wake = () => { if (!raf) raf = requestAnimationFrame(loop); };
    document.addEventListener("visibilitychange", wake);
    if (reduce) addEventListener("scroll", () => { lastScroll = -1; wake(); }, { passive: true });
    let rt; addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(() => { build(); wake(); }, 150); });
    build(); wake();
  }

  // globe.js sits beside this file and carries the same ?v=
  const go = () => {
    if (window.Globe) return start();
    const s = document.createElement("script");
    s.src = me ? me.src.replace(/field\.js(\?.*)?$/, "globe.js$1") : "globe.js";
    s.onload = start; document.head.appendChild(s);
  };
  const fl = document.fonts && document.fonts.load ? Promise.race([document.fonts.load('400 11px "Martian Mono"'), new Promise((r) => setTimeout(r, 1200))]) : Promise.resolve();
  fl.then(go, go);
})();
