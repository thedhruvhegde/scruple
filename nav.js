/* nav.js: the top bar and the light, shared by every page.
 *
 * markup it expects (stamped into each page by tools/site_chrome.py):
 *   header.bar
 *     nav#nav > ul.nav-main  the main menu; an item with a panel is li.dd > button.dd-btn[aria-controls] + div.dd-panel
 *     button#nav-menu        Menu, shown under 1100px; opens nav#nav as one dark sheet
 *     span.bar-rule > i      the bottom edge: i is the ====> fill of reading progress
 *   a.skip                   first in the body, href="#top" pointing at main; shown only on focus
 *
 * to add it to a page: link site.css, stamp the chrome, then
 *   <script src="nav.js" defer></script>   (or ../nav.js one level down)
 *
 * it only reads layout on scroll and flips attributes, so state changes instantly, no fades.
 */
(() => {
  "use strict";
  const bar = document.querySelector(".bar"), nav = document.getElementById("nav");
  if (!bar || !nav) return;

  /* ---------- the reading ruler ---------- */
  const rule = bar.querySelector(".bar-rule"), fill = rule && rule.querySelector("i");
  let queued = false, cw = 0, lastFill = -1;
  function measure() {
    if (!rule) return;
    const p = document.createElement("span");
    p.textContent = "0".repeat(40); p.style.cssText = "position:absolute;visibility:hidden";
    rule.appendChild(p); cw = p.getBoundingClientRect().width / 40; p.remove();
    lastFill = -1;
  }
  function mark() {
    queued = false;
    if (!fill || !cw) return;
    const max = document.documentElement.scrollHeight - innerHeight, p = max > 0 ? Math.min(1, Math.max(0, scrollY / max)) : 0;
    // whole characters only, so the ====> lands on the ruler's own grid
    const n = Math.max(0, Math.round(p * Math.floor(rule.clientWidth / cw)));
    if (n !== lastFill) { fill.style.width = (n * cw).toFixed(2) + "px"; lastFill = n; }
  }
  const queue = () => { if (!queued) { queued = true; requestAnimationFrame(mark); } };
  addEventListener("scroll", queue, { passive: true });
  addEventListener("resize", () => { measure(); queue(); });
  measure(); mark();
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => { measure(); mark(); });

  /* ---------- skip link: move focus into main, not just the scroll ---------- */
  const skip = document.querySelector("a.skip");
  if (skip) skip.addEventListener("click", () => {
    const m = document.getElementById(decodeURIComponent(skip.hash.slice(1)));
    if (m) { m.tabIndex = -1; m.focus({ preventScroll: true }); }
  });

  /* ---------- the menus: one panel open at a time ----------
     A click toggles; on a fine pointer, hovering opens it too and leaving closes it after a
     short grace, so a diagonal move to the panel does not drop it. Escape closes and returns
     focus to the button; a click anywhere else closes. Under 1100px every group is open
     inside the Menu sheet, so the buttons do nothing there. */
  const wide = matchMedia("(min-width: 1100px)"), fine = matchMedia("(hover: hover) and (pointer: fine)");
  const dds = [...nav.querySelectorAll(".dd-btn")];
  const close = (except) => dds.forEach((b) => { if (b !== except) b.setAttribute("aria-expanded", "false"); });
  dds.forEach((b) => {
    const li = b.parentElement; let t = 0, hovered = -1e9;
    b.addEventListener("click", () => {
      if (!wide.matches) return;
      // a click that lands just after the hover opened the panel keeps it open
      const open = performance.now() - hovered < 600 || b.getAttribute("aria-expanded") !== "true";
      close(b); b.setAttribute("aria-expanded", String(open));
    });
    li.addEventListener("pointerenter", (e) => { if (e.pointerType !== "mouse" || !wide.matches || !fine.matches) return; clearTimeout(t); close(b); if (b.getAttribute("aria-expanded") !== "true") hovered = performance.now(); b.setAttribute("aria-expanded", "true"); });
    li.addEventListener("pointerleave", (e) => { if (e.pointerType !== "mouse" || !wide.matches) return; clearTimeout(t); t = setTimeout(() => b.setAttribute("aria-expanded", "false"), 180); });
    li.addEventListener("focusout", (e) => { if (wide.matches && !li.contains(e.relatedTarget)) b.setAttribute("aria-expanded", "false"); });
  });
  const syncNarrow = () => dds.forEach((b) => b.setAttribute("aria-expanded", wide.matches ? "false" : "true"));
  syncNarrow();

  /* ---------- the narrow-screen menu ---------- */
  const btn = document.getElementById("nav-menu");
  const isOpen = () => !!btn && btn.getAttribute("aria-expanded") === "true";
  function set(open) { if (!btn) return; btn.setAttribute("aria-expanded", String(open)); bar.classList.toggle("open", open); }
  if (btn) btn.addEventListener("click", () => { set(!isOpen()); if (isOpen()) { const f = nav.querySelector("a, button"); if (f) f.focus({ preventScroll: true }); } });
  nav.addEventListener("click", (e) => { if (e.target.closest("a")) { set(false); if (wide.matches) close(); } });
  addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    const open = dds.find((b) => wide.matches && b.getAttribute("aria-expanded") === "true");
    if (open) { close(); open.focus(); return; }
    if (isOpen()) { set(false); btn.focus(); }
  });
  addEventListener("pointerdown", (e) => { if (bar.contains(e.target)) return; if (isOpen()) set(false); if (wide.matches) close(); });
  wide.addEventListener("change", () => { set(false); syncNarrow(); });
})();

/* ---------- one focal motion at a time ----------
 * Everything that animates (the hero, the panels) registers here, and only the one whose
 * visible part sits nearest the middle of the viewport moves; the others hold a still frame, and
 * whatever is off-screen does nothing. window.Focal.add(el) registers, Focal.is(el) asks. */
window.Focal = window.Focal || (() => {
  const items = new Set();
  let cur = null, dirty = true;
  function pick() {
    dirty = false;
    const H = innerHeight, mid = H * 0.5;
    let best = null, bd = 1e9;
    for (const el of items) {
      const b = el.getBoundingClientRect();
      if (!b.width || b.bottom <= 0 || b.top >= H) continue;
      const top = Math.max(0, b.top), bot = Math.min(H, b.bottom);
      if (bot - top < Math.min(b.height, H) * 0.4) continue;   // mostly out of view: not a candidate
      const d = Math.abs((top + bot) / 2 - mid);
      if (d < bd - 1) { bd = d; best = el; }
    }
    cur = best;
  }
  const mark = () => { dirty = true; };
  addEventListener("scroll", mark, { passive: true });
  addEventListener("resize", mark);
  return { add(el) { items.add(el); dirty = true; }, is(el) { if (dirty) pick(); return cur === el; } };
})();

/* ---------- the light ----------
 * Behind every page, one fixed canvas holds a quiet field of characters: the site's ledger grid, a
 * dot every few cells and a + at each block corner. Under it, hidden, is a journal (entries, debits,
 * credits) laid out in aligned columns. Light reveals it, from two sources:
 *   the lantern  follows the pointer, small and soft. It is raking light: each cell has a little
 *                relief, so cells whose slope faces the lamp read brighter, and it leaves a slow,
 *                faint trail. On touch screens, and before the pointer moves, it drifts on its own.
 *   the spill    every element with data-light (the screens) throws a little light on the field
 *                around it, in the colour of its state: pine for pass, brass for money, vermilion
 *                for a block. Pages set data-light, data-light-i (strength) and data-light-r (reach).
 * Reading areas are masked out: headings, paragraphs, lists, buttons, cards, tables, captions and
 * screens are measured each frame the page moves, and no light lands within them or within a soft
 * 24 px margin around them, so the journal shows only in gutters and never behind or over words.
 * Under reduced motion the field is drawn still, lit by one fixed lamp, and nothing moves.
 * It pauses when the tab is hidden; a frame is one pattern fill plus the lit cells from an atlas. */
(() => {
  "use strict";
  const doc = document.documentElement;
  if (doc.classList.contains("theme-paper") || !document.body) return;
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const fine = matchMedia("(hover: hover) and (pointer: fine)").matches;
  const cv = document.createElement("canvas");
  cv.className = "lightfield"; cv.setAttribute("aria-hidden", "true");
  const ctx = cv.getContext("2d");
  if (!ctx) return;
  document.body.prepend(cv);
  doc.classList.add("lit");

  const INK = ["#F6F0DC", "#EAC76E", "#7FD3A8", "#F4865E", "#9CC0FF", "#33415F"];   // bone brass pine verm sky dim
  const BONE = 0, BRASS = 1, PINE = 2, DIM = 5, NAMED = { bone: 0, brass: 1, pine: 2, verm: 3, sky: 4 };
  const LV = 12, FS = 11, BLK = 48;
  function hash(a, b) { let h = Math.imul(a ^ 0x9e3779b9, 0x85ebca6b) ^ Math.imul(b + 0x632be5ab, 0xc2b2ae35); h ^= h >>> 15; h = Math.imul(h, 0x2c1b3c6d); h ^= h >>> 12; return (h >>> 0) / 4294967296; }
  const mod = (a, n) => ((a % n) + n) % n;
  function vn(x, y) {
    const xi = Math.floor(x), yi = Math.floor(y); let xf = x - xi, yf = y - yi; xf = xf * xf * (3 - 2 * xf); yf = yf * yf * (3 - 2 * yf);
    const a = hash(xi, yi), b = hash(xi + 1, yi), c = hash(xi, yi + 1), d = hash(xi + 1, yi + 1);
    return a + (b - a) * xf + (c - a) * yf + (a - b - c + d) * xf * yf;
  }

  /* the hidden journal: four rows an entry (head, debit, credit, a rule), one 48-column page a block */
  const KIND = [["capture", "cardholder", "merchant"], ["refund", "merchant", "cardholder"], ["chargeback", "merchant", "cardholder"],
    ["fee:chargeback", "merchant", "processor:fees"], ["fee:arbitration", "merchant", "network:fees"], ["reversal", "cardholder", "merchant"]];
  const hex = (a, b) => (Math.floor(hash(a, b) * 65536) | 0x1000).toString(16).slice(-4);
  const pad = (x, n) => (x.length >= n ? x.slice(0, n) : x + " ".repeat(n - x.length)), lp = (x, n) => " ".repeat(Math.max(0, n - x.length)) + x;
  const cache = new Map();
  function cellText(block, wr) {
    const key = block * 100003 + wr;
    let s = cache.get(key);
    if (s === undefined) {
      const e = Math.floor(wr / 4), part = mod(wr, 4), h = (k) => hash(block * 977 + e, k), K = KIND[Math.floor(h(1) * KIND.length)];
      const amt = (K[0].startsWith("fee") ? (K[0] === "fee:chargeback" ? 15 : 25) : 12 + h(2) * 460).toFixed(2);
      const acct = (x) => (x === "cardholder" ? "cardholder:t-" + hex(e, block) : x === "merchant" ? "merchant:m-" + String(1 + Math.floor(h(3) * 40)).padStart(2, "0") : x);
      if (part === 0) s = pad(" je-" + String(Math.floor(h(4) * 90000) + 10000) + "  " + K[0], BLK);
      else if (part === 1) s = pad("   Dr " + pad(acct(K[1]), 24) + lp(amt, 10), BLK);
      else if (part === 2) s = pad("   Cr " + pad(acct(K[2]), 24) + lp(amt, 10) + "  =0", BLK);
      else s = pad(" " + "-".repeat(44), BLK);
      if (cache.size > 6000) cache.clear();
      cache.set(key, s);
    }
    return s;
  }

  let DPR = 1, W = 0, H = 0, CW = 7, CH = 16, COLS = 0, ROWS = 0, GW = 0, GH = 0, atlas = [], pattern = null;
  let I = null, CO = null, touched = [], E = null, elive = [], M = null;
  const buckets = INK.map(() => Array.from({ length: LV }, () => []));
  function build() {
    DPR = Math.min(devicePixelRatio || 1, 2); W = innerWidth; H = innerHeight;
    cv.width = Math.round(W * DPR); cv.height = Math.round(H * DPR);
    ctx.font = `400 ${FS}px "Martian Mono", ui-monospace, Menlo, monospace`;
    CW = ctx.measureText("0").width || 7; CH = 16;
    COLS = Math.ceil(W / CW) + 1; ROWS = Math.ceil(H / CH) + 2;
    I = new Float32Array(COLS * ROWS); CO = new Uint8Array(COLS * ROWS); touched = []; E = new Float32Array(COLS * ROWS); elive = []; M = new Float32Array(COLS * ROWS).fill(1); maskKey = "";
    GW = Math.ceil(CW * DPR) + 2; GH = Math.ceil(CH * DPR);
    atlas = INK.map((c) => {
      const a = document.createElement("canvas"); a.width = GW * 95; a.height = GH;
      const x = a.getContext("2d"); x.font = `400 ${FS * DPR}px "Martian Mono", ui-monospace, Menlo, monospace`; x.textBaseline = "middle"; x.fillStyle = c;
      for (let g = 0; g < 95; g++) x.fillText(String.fromCharCode(32 + g), g * GW + 1, GH / 2);
      return a;
    });
    // the unlit field, one block wide and four rows tall: dots on a 3 x 2 grid, a + at each block corner
    const t = document.createElement("canvas"); t.width = Math.round(BLK * CW * DPR); t.height = Math.round(4 * CH * DPR);
    const x = t.getContext("2d");
    for (let r = 0; r < 4; r++) for (let c = 0; c < BLK; c++) {
      const k = c === 0 && r === 0 ? 43 : c % 3 === 0 && r % 2 === 0 ? 46 : 0;
      if (!k) continue;
      x.globalAlpha = k === 43 ? 0.5 : 0.36;
      x.drawImage(atlas[DIM], (k - 32) * GW, 0, GW, GH, Math.round(c * CW * DPR), Math.round(r * CH * DPR), GW, GH);
    }
    pattern = ctx.createPattern(t, "repeat");
  }

  /* the reading mask: 1 where light may land, 0 inside a reading area, a soft ramp between */
  const READ = "main h1, main h2, main h3, main h4, main p, main li, main pre, main table, main dl, main figure, main label, main input, main textarea, main select, main button, main .btn, main .hb, main .card, main .pcard, main .stat, main .screen, main .msg, main .step, main .tw, main form, main .wf, main .tile, main .plan, main details, main .facts li, .sf, body > footer p, body > footer li, body > footer a, main footer p, main footer li, main footer a, .bar";
  const FALL = 24;
  let readEls = [], maskKey = "", maskN = 0;
  function maskFor(fy) {
    if (!(maskN++ % 90) || !readEls.length) readEls = [...document.querySelectorAll(READ)];
    const rects = [];
    for (const el of readEls) {
      const b = el.getBoundingClientRect();
      if (!b.width || !b.height || b.bottom < -FALL || b.top > H + FALL || b.right < -FALL || b.left > W + FALL) continue;
      rects.push(b);
    }
    const key = Math.round(fy) + "|" + rects.length + "|" + rects.map((b) => Math.round(b.top) + ":" + Math.round(b.left) + ":" + Math.round(b.width) + ":" + Math.round(b.height)).join(",");
    if (key === maskKey) return;
    maskKey = key; M.fill(1);
    for (const b of rects) {
      const c0 = Math.max(0, Math.floor((b.left - FALL) / CW)), c1 = Math.min(COLS - 1, Math.ceil((b.right + FALL) / CW));
      const r0 = Math.max(0, Math.floor((b.top - FALL + fy) / CH)), r1 = Math.min(ROWS - 1, Math.ceil((b.bottom + FALL + fy) / CH));
      for (let r = r0; r <= r1; r++) {
        const cy = r * CH - fy + CH / 2, dy = Math.max(b.top - cy, 0, cy - b.bottom);
        for (let c = c0; c <= c1; c++) {
          const cx = c * CW + CW / 2, dx = Math.max(b.left - cx, 0, cx - b.right), d = dx || dy ? Math.hypot(dx, dy) : 0;
          const k = d >= FALL ? 1 : (d / FALL) * (d / FALL), j = r * COLS + c;
          if (k < M[j]) M[j] = k;
        }
      }
    }
  }

  /* the lantern */
  const lamp = { x: 0, y: 0, tx: 0, ty: 0, live: false, last: -1e9, amb: 1, init: false };
  if (fine && !reduce) {
    addEventListener("pointermove", (e) => { if (e.pointerType === "touch") return; lamp.tx = e.clientX; lamp.ty = e.clientY; lamp.live = true; lamp.last = performance.now(); wake(); }, { passive: true });
    doc.addEventListener("pointerleave", () => { lamp.live = false; });
  } else if (!reduce) {
    addEventListener("touchmove", (e) => { const t = e.touches[0]; if (!t) return; lamp.tx = t.clientX; lamp.ty = t.clientY; lamp.live = true; lamp.last = performance.now(); }, { passive: true });
    addEventListener("touchend", () => { lamp.live = false; }, { passive: true });
  }
  let SP = [];

  function add(i, v, col) {
    v *= M[i];
    if (v <= 0.015) return;
    if (I[i] === 0) { touched.push(i); CO[i] = col; } else if (v > I[i] * 0.6) CO[i] = col;
    I[i] = Math.min(1.2, I[i] + v);
  }
  function frame(now) {
    const t = now / 1000, oy = (scrollY || 0) * 0.5, r0 = Math.floor(oy / CH), fy = oy - r0 * CH;
    maskFor(fy);
    let lx, ly, li;
    const ambX = W * (0.62 + 0.26 * Math.sin(t * 0.08)), ambY = H * (0.3 + 0.18 * Math.sin(t * 0.12 + 1));
    if (reduce) { lx = W * 0.92; ly = H * 0.12; li = 0.45; }
    else {
      const follow = lamp.live || (now - lamp.last) < 2500;
      lamp.amb += ((follow ? 0 : 1) - lamp.amb) * 0.02;
      if (!lamp.init) { lamp.x = ambX; lamp.y = ambY; lamp.init = true; }
      const gx = follow ? lamp.tx : ambX, gy = follow ? lamp.ty : ambY, k = follow ? 0.08 : 0.025;
      lamp.x += (gx - lamp.x) * k; lamp.y += (gy - lamp.y) * k;
      lx = lamp.x; ly = lamp.y; li = 1 - 0.4 * lamp.amb;
    }

    // the trail: where the lantern was fades slowly, over about a second
    let n = 0;
    for (let q = 0; q < elive.length; q++) { const j = elive[q], v = E[j] * (reduce ? 0 : 0.94); if (v < 0.03) E[j] = 0; else { E[j] = v; elive[n++] = j; } }
    elive.length = n;
    const R = W < 760 ? 120 : 170, c0 = Math.max(0, Math.floor((lx - R) / CW)), c1 = Math.min(COLS - 1, Math.ceil((lx + R) / CW));
    const rr0 = Math.max(0, Math.floor((ly + fy - R) / CH)), rr1 = Math.min(ROWS - 1, Math.ceil((ly + fy + R) / CH));
    for (let r = rr0; r <= rr1; r++) {
      const cy = r * CH - fy + CH / 2, wr = r + r0;
      for (let c = c0; c <= c1; c++) {
        const cx = c * CW + CW / 2, dx = lx - cx, dy = ly - cy, d = Math.hypot(dx, dy);
        if (d >= R) continue;
        // raking: the relief's slope against the direction to the lamp
        const hx = vn((c + 1) * 0.21, wr * 0.42) - vn((c - 1) * 0.21, wr * 0.42), hy = vn(c * 0.21, (wr + 1) * 0.42) - vn(c * 0.21, (wr - 1) * 0.42);
        const sh = 0.62 + 2.2 * ((hx * dx + hy * dy) / (d || 1));
        const f = 1 - d / R, v = f * (0.4 + 0.6 * f) * li * Math.max(0.25, Math.min(1.3, sh)) * 0.6;
        const j = r * COLS + c;
        if (v > E[j]) { if (!E[j]) elive.push(j); E[j] = v; }
      }
    }
    for (const j of elive) add(j, E[j], E[j] > 0.5 ? BONE : BRASS);

    /* the spill around each lit screen: faint, and only in the gutters */
    if (!(frame.n++ % 30) || !SP.length) SP = [...document.querySelectorAll("[data-light]")];
    for (let k = 0; k < SP.length; k++) {
      const el = SP[k], b = el.getBoundingClientRect();
      if (b.bottom < -120 || b.top > H + 120 || !b.width) continue;
      const col = NAMED[el.dataset.light] ?? PINE, S = Math.min(80, +(el.dataset.lightR || 60)), str = +(el.dataset.lightI || 1) * (reduce ? 0.9 : 0.9 + 0.1 * Math.sin(t * 1.2 + k * 1.9));
      const ra = Math.max(0, Math.floor((b.top - S + fy) / CH)), rb = Math.min(ROWS - 1, Math.ceil((b.bottom + S + fy) / CH));
      const ca = Math.max(0, Math.floor((b.left - S) / CW)), cb = Math.min(COLS - 1, Math.ceil((b.right + S) / CW));
      for (let r = ra; r <= rb; r++) {
        const cy = r * CH - fy + CH / 2, oyd = cy < b.top ? b.top - cy : cy > b.bottom ? cy - b.bottom : 0;
        for (let c = ca; c <= cb; c++) {
          const cx = c * CW + CW / 2, oxd = cx < b.left ? b.left - cx : cx > b.right ? cx - b.right : 0;
          if (!oxd && !oyd) { c = Math.max(c, Math.floor(b.right / CW) - 1); continue; }
          const d = Math.hypot(oxd, oyd); if (d >= S) continue;
          const f = 1 - d / S; add(r * COLS + c, 0.32 * str * f * f * (0.7 + 0.6 * hash(c, r + r0)), col);
        }
      }
    }

    /* draw: the unlit field, then every lit cell from the atlas, bucketed by colour and level */
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, cv.width, cv.height);
    ctx.save(); ctx.translate(0, -Math.round(mod(oy, 4 * CH) * DPR)); ctx.fillStyle = pattern; ctx.fillRect(0, 0, cv.width, cv.height + 4 * CH * DPR); ctx.restore();
    for (const i of touched) {
      const v = I[i]; I[i] = 0;
      const r = (i / COLS) | 0, c = i - r * COLS, wr = r + r0;
      let k = cellText(Math.floor(c / BLK), wr).charCodeAt(c % BLK);
      if (k === 32) { const cc = c % BLK, pr = mod(wr, 4); k = cc === 0 && pr === 0 ? 43 : cc % 3 === 0 && pr % 2 === 0 ? 46 : 0; if (!k) continue; }
      const lv = Math.min(LV - 1, Math.floor(Math.min(1, v) * LV * 0.92));
      if (lv < 1) continue;
      buckets[CO[i]][lv].push(c * CW, r * CH - fy, k);
    }
    touched.length = 0;
    for (let col = 0; col < INK.length; col++) for (let lv = 1; lv < LV; lv++) {
      const b = buckets[col][lv]; if (!b.length) continue;
      ctx.globalAlpha = Math.pow(lv / (LV - 1), 1.25) * 0.8; const a = atlas[col];
      for (let q = 0; q < b.length; q += 3) ctx.drawImage(a, (b[q + 2] - 32) * GW, 0, GW, GH, Math.round(b[q] * DPR) - 1, Math.round(b[q + 1] * DPR), GW, GH);
      b.length = 0;
    }
    ctx.globalAlpha = 1;
  }
  frame.n = 0;

  let raf = 0, ready = false;
  const loop = (now) => { raf = 0; if (document.hidden) return; frame(now); if (!reduce) raf = requestAnimationFrame(loop); };
  function wake() { if (ready && !raf) raf = requestAnimationFrame(loop); }
  document.addEventListener("visibilitychange", wake);
  if (reduce) addEventListener("scroll", wake, { passive: true });
  let rt; addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(() => { build(); wake(); }, 100); });

  const go = () => { build(); ready = true; wake(); };
  const fl = document.fonts && document.fonts.load ? Promise.race([document.fonts.load(`400 ${FS}px "Martian Mono"`), new Promise((r) => setTimeout(r, 1200))]) : Promise.resolve();
  fl.then(go, go);
})();
