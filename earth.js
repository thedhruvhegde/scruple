/* earth.js: the home page's earth, a lit sphere drawn in coloured characters.
 *
 *   Earth.create(canvas, options) -> { redraw() }
 *
 * Every character cell of the canvas that falls on the sphere is ray-cast once at layout: its
 * latitude, its longitude relative to the sub-viewer point, how the sun lights it (lambert),
 * its share of the sun glint, and how close it sits to the limb. A frame then only turns the
 * planet: it adds the spin to every longitude and looks the cell up in textures built once.
 * Ocean is deep blue going teal over the shelves, land is bone and soft mint, the night side
 * keeps a dim land outline with city lights, the limb carries a teal-blue halo, and payments
 * travel as mint comets on great-circle arcs between pairs of cities.
 *
 * It turns slowly on its own and with the scroll position (options.scroll, degrees per pixel).
 * Rendering is capped (options.fps), stops while the canvas is off screen or the tab is hidden,
 * the canvas is sized to the device pixel ratio but never past 2x or ~5 megapixels, and under
 * prefers-reduced-motion the earth is drawn once and holds still.
 *
 * options: geom(W, H) -> { cx, cy, R, cw, ch, font }   placement and character grid, in CSS px
 *          lon0, speed (deg/s), scroll (deg/px), tilt (rad), light [x, y, z], arcs (bool),
 *          atmo (halo band, in radii), haloR, limb (haze on the disc, 0-1), fps, t0,
 *          skip(W, H) -> { x, y, w, h } or null: a panel drawn over the canvas; cells under it are skipped
 * Land: Natural Earth (public domain) rasterised to 1024x512, run-length encoded at the end of
 * this file (SCRUMPLE_LAND). Adapted from the "orbit" concept's renderer, recoloured.
 */
(function () {
  "use strict";
  const TW = 1024, TH = 512, D2R = Math.PI / 180;
  const clamp = (x, a, b) => (x < a ? a : x > b ? b : x);
  const sstep = (a, b, x) => { const t = clamp((x - a) / (b - a), 0, 1); return t * t * (3 - 2 * t); };
  const hex = (h) => [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)];
  function hash(a, b) { let h = Math.imul(a ^ 0x9e3779b9, 0x85ebca6b) ^ Math.imul(b + 0x632be5ab, 0xc2b2ae35); h ^= h >>> 15; h = Math.imul(h, 0x2c1b3c6d); h ^= h >>> 12; return (h >>> 0) / 4294967296; }
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;

  /* ---------- textures (built once) ---------- */
  let TEX = null;
  function textures() {
    if (TEX) return TEX;
    const N = TW * TH, m = new Uint8Array(N), bin = atob(window.SCRUMPLE_LAND);
    for (let i = 0, p = 0, cur = 0; i < bin.length; cur ^= 1) {
      let n = 0, sh = 0, b; do { b = bin.charCodeAt(i++); n |= (b & 127) << sh; sh += 7; } while (b & 128);
      m.fill(cur, p, p + n); p += n;
    }
    const blur = (src, rad) => {
      const a = new Float32Array(N), o = new Float32Array(N);
      for (let y = 0; y < TH; y++) { let s = 0; const r0 = y * TW;
        for (let x = -rad; x <= rad; x++) s += src[r0 + ((x + TW) % TW)];
        for (let x = 0; x < TW; x++) { a[r0 + x] = s / (2 * rad + 1); s += src[r0 + ((x + rad + 1) % TW)] - src[r0 + ((x - rad + TW) % TW)]; } }
      for (let x = 0; x < TW; x++) { let s = 0;
        for (let y = -rad; y <= rad; y++) s += a[clamp(y, 0, TH - 1) * TW + x];
        for (let y = 0; y < TH; y++) { o[y * TW + x] = s / (2 * rad + 1); s += a[clamp(y + rad + 1, 0, TH - 1) * TW + x] - a[clamp(y - rad, 0, TH - 1) * TW + x]; } }
      return o;
    };
    const near = blur(m, 5), inland = blur(m, 9);
    // city lights for the night side
    const CITIES = [[40.7,-74],[51.5,0],[48.9,2.3],[50.1,8.7],[52.5,13.4],[41.9,12.5],[40.4,-3.7],[55.7,37.6],[41,29],[30,31.2],[6.5,3.4],[-1.3,36.8],[-26.2,28],
      [25.2,55.3],[19.1,72.9],[28.6,77.2],[13,77.6],[1.35,103.8],[13.7,100.5],[22.3,114.2],[31.2,121.5],[39.9,116.4],[35.7,139.7],[37.6,127],[-33.9,151.2],[-37.8,145],
      [37.8,-122.4],[34,-118.2],[47.6,-122.3],[41.9,-87.6],[29.8,-95.4],[25.8,-80.2],[43.7,-79.4],[45.5,-73.6],[19.4,-99.1],[4.7,-74.1],[-12,-77],[-23.5,-46.6],[-22.9,-43.2],
      [-34.6,-58.4],[-33.4,-70.6],[33.6,-7.6],[24.7,46.7],[35.7,51.4],[23.8,90.4],[14.6,121],[-6.2,106.8],[59.3,18.1],[53.3,-6.2],[38.7,-9.1],[45.4,-75.7],[39.7,-104.9]];
    const LW = 512, LH = 256, lights = new Float32Array(LW * LH);
    for (const [la, lo] of CITIES) {
      const cx = (lo + 180) / 360 * LW, cy = (90 - la) / 180 * LH;
      for (let dy = -6; dy <= 6; dy++) for (let dx = -8; dx <= 8; dx++) {
        const x = ((Math.floor(cx) + dx) % LW + LW) % LW, y = clamp(Math.floor(cy) + dy, 0, LH - 1);
        const v = Math.exp(-(dx * dx + dy * dy) / 5);
        lights[y * LW + x] = Math.max(lights[y * LW + x], v);
      }
    }
    TEX = { m, near, inland, lights, LW, LH };
    return TEX;
  }

  /* ---------- palette: the verdict page's colours ---------- */
  const C = {
    nightSea: hex("#040A18"), sea: hex("#0B2B60"), seaLit: hex("#2463B4"), shallow: hex("#2BB5B0"), glint: hex("#E9FFF6"),
    landLo: hex("#5E8A7A"), mint: hex("#8FEBC4"), bone: hex("#F1EDE0"), boneHi: hex("#FFFFFF"), ice: hex("#E6EBEF"),
    nightLand: hex("#26364F"), city: hex("#9FF2CF"), cityHot: hex("#F1FFF8"),
    atm: hex("#4FA8F0"), atmHi: hex("#9BEFE0"),
  };
  const RAMP_SEA = " ·.,:;~=+";
  const RAMP_LAND = ".:;=+*xoX#%";

  /* ---------- payment streams between cities ---------- */
  const CITY = {
    nyc: [40.7, -74], lon: [51.5, -0.1], fra: [50.1, 8.7], par: [48.9, 2.3], mad: [40.4, -3.7], lag: [6.5, 3.4], sao: [-23.5, -46.6],
    mex: [19.4, -99.1], sfo: [37.8, -122.4], tor: [43.7, -79.4], nai: [-1.3, 36.8], dxb: [25.2, 55.3], bom: [19.1, 72.9], sin: [1.35, 103.8],
    bog: [4.7, -74.1], jnb: [-26.2, 28], mia: [25.8, -80.2], chi: [41.9, -87.6], dub: [53.3, -6.2], cai: [30, 31.2], bue: [-34.6, -58.4],
    tyo: [35.7, 139.7], hkg: [22.3, 114.2], syd: [-33.9, 151.2], sea: [47.6, -122.3],
  };
  const PAIRS = [["nyc","lon"],["sfo","fra"],["sao","mad"],["mex","nyc"],["lag","lon"],["tor","par"],["bog","mia"],["nai","dxb"],["jnb","fra"],
    ["mia","sao"],["chi","dub"],["lon","dxb"],["cai","par"],["bue","lag"],["nyc","sao"],["sfo","nyc"],["dxb","bom"],["mad","lag"],["fra","sin"],
    ["sin","tyo"],["hkg","syd"],["sea","tyo"],["bom","sin"],["sfo","hkg"]];
  const geo = (la, lo) => { const a = la * D2R, b = lo * D2R; return [Math.cos(a) * Math.sin(b), Math.sin(a), Math.cos(a) * Math.cos(b)]; };
  function buildArcs() {
    return PAIRS.map(([a, b], k) => {
      const A = geo(...CITY[a]), B = geo(...CITY[b]);
      const om = Math.acos(clamp(A[0] * B[0] + A[1] * B[1] + A[2] * B[2], -1, 1)), so = Math.sin(om);
      const n = 64, pts = [], h = 0.035 + om * 0.11;
      for (let i = 0; i <= n; i++) {
        const t = i / n, s1 = Math.sin((1 - t) * om) / so, s2 = Math.sin(t * om) / so, alt = 1 + h * Math.sin(Math.PI * t);
        pts.push([(A[0] * s1 + B[0] * s2) * alt, (A[1] * s1 + B[1] * s2) * alt, (A[2] * s1 + B[2] * s2) * alt]);
      }
      return { pts, A, B, phase: hash(k, 7), speed: 0.1 + 0.07 * hash(k, 3) };
    });
  }

  // colours are quantised and their CSS strings cached, so a frame builds no strings
  const STYLE = new Map();
  function style(r, g, b) {
    const k = ((r | 0) >> 2) << 12 | ((g | 0) >> 2) << 6 | ((b | 0) >> 2);
    let s = STYLE.get(k);
    if (!s) { s = `rgb(${((k >> 12) & 63) << 2},${((k >> 6) & 63) << 2},${(k & 63) << 2})`; STYLE.set(k, s); }
    return s;
  }

  /* ---------- one globe ---------- */
  function create(canvas, o) {
    const ctx = canvas.getContext("2d");
    if (!ctx || !window.SCRUMPLE_LAND) return null;
    const T = textures();
    const arcs = o.arcs ? buildArcs() : [];
    let W = 0, H = 0, cx = 0, cy = 0, R = 0, fontPx = 10, dpr = 1;
    let N = 0, X, Y, LAT, BLON, LAM, SPEC, LIMB, RND, atmo = [];
    const tilt = o.tilt ?? 0.4, ct = Math.cos(tilt), st = Math.sin(tilt);
    const L = (() => { const v = o.light || [-0.6, 0.55, 0.58]; const l = Math.hypot(...v); return v.map((x) => x / l); })();
    const Hh = (() => { const v = [L[0], L[1], L[2] + 1]; const l = Math.hypot(...v); return v.map((x) => x / l); })();
    const out = [0, 0, 0];
    const lay = document.createElement("canvas"), lx = lay.getContext("2d");

    function layout() {
      W = canvas.clientWidth; H = canvas.clientHeight;
      if (!W || !H) return false;
      dpr = Math.min(2, window.devicePixelRatio || 1);
      const MAXPX = 5e6; if (W * H * dpr * dpr > MAXPX) dpr = Math.max(1, Math.sqrt(MAXPX / (W * H)));
      canvas.width = lay.width = Math.round(W * dpr); canvas.height = lay.height = Math.round(H * dpr);
      // cells under an opaque panel (o.skip, a rect in canvas px) are never seen: skip them
      const sk = o.skip ? o.skip(W, H) : null;
      const g = o.geom(W, H); cx = g.cx; cy = g.cy; R = g.R; fontPx = g.font;
      const cw = g.cw, ch = g.ch;
      const ox = cx - Math.round(cx / cw) * cw, oy = cy - Math.round(cy / ch) * ch;
      const cols = Math.ceil(W / cw) + 2, rows = Math.ceil(H / ch) + 2;
      const xs = [], ys = [], la = [], lo = [], lm = [], sp = [], li = [], rn = [];
      atmo = [];
      for (let j = 0; j < rows; j++) {
        const y = oy + j * ch; if (y < -ch || y > H + ch) continue;
        const dy = (cy - y) / R; if (Math.abs(dy) > 1 + (o.atmo ?? 0.1)) continue;
        for (let i = 0; i < cols; i++) {
          const x = ox + i * cw; if (x < -cw || x > W + cw) continue;
          const dx = (x - cx) / R, d2 = dx * dx + dy * dy;
          if (sk && x > sk.x && x < sk.x + sk.w && y > sk.y && y < sk.y + sk.h) continue;
          if (d2 < 1) {
            const nz = Math.sqrt(1 - d2);
            const wy = dy * ct + nz * st, wz = -dy * st + nz * ct, wx = dx;
            xs.push(x); ys.push(y);
            la.push(Math.asin(clamp(wy, -1, 1)) / D2R); lo.push(Math.atan2(wx, wz) / D2R);
            lm.push(dx * L[0] + dy * L[1] + nz * L[2]);
            sp.push(Math.pow(Math.max(0, dx * Hh[0] + dy * Hh[1] + nz * Hh[2]), 70));
            li.push(Math.pow(1 - nz, 2.6)); rn.push(hash(i * 31 + 7, j * 17 + 3));
          } else {
            const d = Math.sqrt(d2), band = o.atmo ?? 0.1;
            if (d < 1 + band) {
              const lit = Math.max(0, (dx / d) * L[0] + (dy / d) * L[1]);
              const f = Math.pow(1 - (d - 1) / band, 1.6);
              const a = f * (0.15 + 0.85 * lit);
              if (a > 0.04) atmo.push({ x, y, a, ch: f > 0.7 ? ":" : f > 0.35 ? "·" : "." });
            }
          }
        }
      }
      N = xs.length; X = Float32Array.from(xs); Y = Float32Array.from(ys); LAT = Float32Array.from(la); BLON = Float32Array.from(lo);
      LAM = Float32Array.from(lm); SPEC = Float32Array.from(sp); LIMB = Float32Array.from(li); RND = Float32Array.from(rn);
      return true;
    }

    // the colour and character of cell i at spin lon0; writes the colour into out, returns the char
    function cell(i, lon0, t) {
      let lon = BLON[i] + lon0; lon = ((lon + 180) % 360 + 360) % 360 - 180;
      const lat = LAT[i], r = RND[i];
      const tx = clamp(((lon + 180) / 360 * TW) | 0, 0, TW - 1), ty = clamp(((90 - lat) / 180 * TH) | 0, 0, TH - 1), ti = ty * TW + tx;
      const land = T.m[ti] === 1, lam = LAM[i], day = sstep(-0.18, 0.28, lam), lit = Math.max(0, lam), limb = LIMB[i];
      let cr, cg, cb, chr;
      if (land) {
        const alat = Math.abs(lat), inl = T.inland[ti];
        let br, bg, bb;
        if (alat > 64 || lat < -58) { [br, bg, bb] = C.ice; }
        else {
          // bone inland, soft mint along the coasts and in the wetter latitudes
          const k = clamp(0.05 + inl * 0.6 + r * 0.3 - (alat < 14 || alat > 45 ? 0.3 : 0), 0, 1);
          br = C.mint[0] + (C.bone[0] - C.mint[0]) * k; bg = C.mint[1] + (C.bone[1] - C.mint[1]) * k; bb = C.mint[2] + (C.bone[2] - C.mint[2]) * k;
        }
        const b = 0.22 + 0.78 * Math.pow(lit, 0.85);
        const s = 0.45 + 0.55 * b;   // shade: low light falls towards the slate-green of the land in shadow
        br = C.landLo[0] + (br - C.landLo[0]) * s; bg = C.landLo[1] + (bg - C.landLo[1]) * s; bb = C.landLo[2] + (bb - C.landLo[2]) * s;
        const f = day * (0.35 + 0.65 * b);
        cr = C.nightLand[0] + (br - C.nightLand[0]) * f; cg = C.nightLand[1] + (bg - C.nightLand[1]) * f; cb = C.nightLand[2] + (bb - C.nightLand[2]) * f;
        chr = RAMP_LAND[clamp(Math.floor((0.05 + 0.82 * Math.pow(b * day, 1.3) + 0.16 * r) * RAMP_LAND.length), 0, RAMP_LAND.length - 1)];
        if (day < 0.35) chr = "-=+*"[(r * 4) | 0];
        if (day < 0.55) {
          const lx = ((lon + 180) / 360 * T.LW) | 0, ly = ((90 - lat) / 180 * T.LH) | 0;
          const v = T.lights[clamp(ly, 0, T.LH - 1) * T.LW + clamp(lx, 0, T.LW - 1)] * (1 - day / 0.55);
          const tw = 0.85 + 0.15 * Math.sin(t * 3 + r * 40);
          if (v * tw > 0.18) {
            const h = clamp(v - 0.5, 0, 1), a = 0.55 + 0.45 * v;
            out[0] = (C.city[0] + (C.cityHot[0] - C.city[0]) * h) * a; out[1] = (C.city[1] + (C.cityHot[1] - C.city[1]) * h) * a; out[2] = (C.city[2] + (C.cityHot[2] - C.city[2]) * h) * a;
            return v > 0.6 ? "*" : v > 0.35 ? "+" : "·";
          }
        }
      } else {
        const sh = T.near[ti], p = Math.pow(lit, 1.2);
        let br = C.sea[0] + (C.seaLit[0] - C.sea[0]) * p, bg = C.sea[1] + (C.seaLit[1] - C.sea[1]) * p, bb = C.sea[2] + (C.seaLit[2] - C.sea[2]) * p;
        if (sh > 0.08) { const k = clamp((sh - 0.08) * 1.5, 0, 0.55) * (0.4 + 0.6 * lit); br += (C.shallow[0] - br) * k; bg += (C.shallow[1] - bg) * k; bb += (C.shallow[2] - bb) * k; }
        cr = C.nightSea[0] + (br - C.nightSea[0]) * day; cg = C.nightSea[1] + (bg - C.nightSea[1]) * day; cb = C.nightSea[2] + (bb - C.nightSea[2]) * day;
        const g = SPEC[i] * day;
        if (g > 0.02) { const k = clamp(g * 1.4, 0, 0.9); cr += (C.glint[0] - cr) * k; cg += (C.glint[1] - cg) * k; cb += (C.glint[2] - cb) * k; }
        const b = 0.06 + 0.62 * lit * day + g * 0.9 + 0.22 * r;
        chr = RAMP_SEA[clamp(Math.floor(b * RAMP_SEA.length), 0, RAMP_SEA.length - 1)];
        if (chr === " ") chr = "·";
      }
      // atmospheric scattering at the limb: the teal-blue halo, on the globe itself
      const k = clamp(limb * (0.25 + 0.85 * day) * (o.limb ?? 1), 0, 0.8);
      const ar = C.atm[0] + (C.atmHi[0] - C.atm[0]) * lit, ag = C.atm[1] + (C.atmHi[1] - C.atm[1]) * lit, ab = C.atm[2] + (C.atmHi[2] - C.atm[2]) * lit;
      out[0] = cr + (ar - cr) * k; out[1] = cg + (ag - cg) * k; out[2] = cb + (ab - cb) * k;
      if (limb > 0.45 && day > 0.2 && !land) chr = ":";
      return chr;
    }

    function project(p, lon0) {
      const c = Math.cos(lon0 * D2R), s = Math.sin(lon0 * D2R);
      const wx = p[0] * c - p[2] * s, wz = p[0] * s + p[2] * c, wy = p[1];
      const vy = wy * ct - wz * st, vz = wy * st + wz * ct;
      return [cx + wx * R, cy - vy * R, vz, wx * wx + vy * vy];
    }

    /* the globe itself (halo, body, characters) goes to an offscreen layer that is redrawn only
       as often as the spin needs, ~10 times a second, or ~20 while the scroll is turning it; each
       frame then composites that layer and draws the payment arcs over it */
    let lastGlobe = -1e9, lastLon = NaN;
    function drawGlobe(t, lon0) {
      const c = lx;
      c.setTransform(dpr, 0, 0, dpr, 0, 0);
      c.clearRect(0, 0, W, H);
      // the halo behind the planet: teal at the rim going to blue and out to nothing
      const hx = cx + L[0] * R * 0.1, hy = cy - L[1] * R * 0.1;
      let g = c.createRadialGradient(hx, hy, R * 0.92, cx, cy, R * (o.haloR ?? 1.45));
      g.addColorStop(0, "rgba(90,210,220,0.34)"); g.addColorStop(0.12, "rgba(70,160,240,0.17)");
      g.addColorStop(0.45, "rgba(50,110,220,0.05)"); g.addColorStop(1, "rgba(7,8,10,0)");
      c.fillStyle = g; c.fillRect(0, 0, W, H);
      // the body, so the sphere reads as a solid under the characters
      g = c.createRadialGradient(cx + L[0] * R * 0.4, cy - L[1] * R * 0.4, R * 0.05, cx, cy, R);
      g.addColorStop(0, "rgba(24,70,140,0.5)"); g.addColorStop(0.7, "rgba(10,28,62,0.72)"); g.addColorStop(1, "rgba(6,14,30,0.9)");
      c.fillStyle = g; c.beginPath(); c.arc(cx, cy, R, 0, Math.PI * 2); c.fill();
      c.font = `600 ${fontPx}px "Martian Mono", ui-monospace, monospace`;
      c.textAlign = "center"; c.textBaseline = "middle";
      for (const a of atmo) { c.fillStyle = `rgba(79,168,240,${(a.a * 0.85).toFixed(2)})`; c.fillText(a.ch, a.x, a.y); }
      for (let i = 0; i < N; i++) {
        const chr = cell(i, lon0, t);
        c.fillStyle = style(out[0], out[1], out[2]);
        c.fillText(chr, X[i], Y[i]);
      }
    }

    function draw(t, force) {
      if (!N && !atmo.length) return;
      const lon0 = (o.lon0 ?? -30) - t * (o.speed ?? 2) - (reduce ? 0 : (window.scrollY || 0) * (o.scroll ?? 0));
      const ts = performance.now(), dl = Math.abs(lon0 - lastLon);
      if (force || !(dl === dl) || ts - lastGlobe >= (dl > 0.25 ? 50 : 100)) { drawGlobe(t, lon0); lastGlobe = ts; lastLon = lon0; }
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(lay, 0, 0);
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      if (arcs.length) drawArcs(t, lastLon);
    }

    function drawArcs(t, lon0) {
      ctx.globalCompositeOperation = "lighter";
      ctx.lineCap = "round";
      for (const a of arcs) {
        const P = a.pts.map((p) => project(p, lon0));
        const vis = P.map((p) => p[2] > 0 || p[3] > 1.0);
        if (!vis.some(Boolean)) continue;
        // the path, faint
        ctx.strokeStyle = "rgba(95,227,179,0.16)"; ctx.lineWidth = 1;
        ctx.beginPath(); let on = false;
        for (let i = 0; i < P.length; i++) { if (vis[i]) { on ? ctx.lineTo(P[i][0], P[i][1]) : ctx.moveTo(P[i][0], P[i][1]); on = true; } else on = false; }
        ctx.stroke();
        // the payment: a comet travelling the arc
        const ph = (t * a.speed + a.phase) % 1.35;
        if (ph <= 1.05) {
          const head = Math.min(1, ph), tail = Math.max(0, ph - 0.28), n = P.length - 1;
          const i0 = Math.floor(tail * n), i1 = Math.floor(head * n);
          for (let i = i0; i < i1; i++) {
            if (!vis[i] || !vis[i + 1]) continue;
            const f = (i - i0) / Math.max(1, i1 - i0);
            ctx.strokeStyle = `rgba(120,240,196,${(0.06 + 0.8 * f * f).toFixed(3)})`; ctx.lineWidth = 0.8 + 1.7 * f;
            ctx.beginPath(); ctx.moveTo(P[i][0], P[i][1]); ctx.lineTo(P[i + 1][0], P[i + 1][1]); ctx.stroke();
          }
          if (ph < 1 && vis[i1]) {
            const p = P[i1];
            const gg = ctx.createRadialGradient(p[0], p[1], 0, p[0], p[1], 10);
            gg.addColorStop(0, "rgba(235,255,246,0.95)"); gg.addColorStop(0.3, "rgba(95,227,179,0.45)"); gg.addColorStop(1, "rgba(95,227,179,0)");
            ctx.fillStyle = gg; ctx.beginPath(); ctx.arc(p[0], p[1], 10, 0, Math.PI * 2); ctx.fill();
          }
        }
        // the two ends, and a ring when a payment lands
        for (const [E, k] of [[a.A, 0], [a.B, 1]]) {
          const p = project(E, lon0);
          if (p[2] <= 0.05) continue;
          const arrive = k === 1 ? clamp(1 - Math.abs(ph - 1) * 8, 0, 1) : 0;
          ctx.fillStyle = `rgba(170,245,215,${((0.5 + 0.5 * arrive) * Math.min(1, p[2] * 3)).toFixed(3)})`;
          ctx.beginPath(); ctx.arc(p[0], p[1], 1.8, 0, Math.PI * 2); ctx.fill();
          if (arrive > 0) { ctx.strokeStyle = `rgba(95,227,179,${(0.6 * arrive).toFixed(3)})`; ctx.lineWidth = 1; ctx.beginPath(); ctx.arc(p[0], p[1], 3 + 9 * (1 - arrive), 0, Math.PI * 2); ctx.stroke(); }
        }
      }
      ctx.globalCompositeOperation = "source-over";
    }

    /* the loop: capped, and only while the canvas is on screen and the tab is visible */
    const t0 = o.t0 ?? 0, start = performance.now(), frame = 1000 / (o.fps ?? 30);
    let visible = false, raf = 0, last = -1e9, ready = layout();
    const now = () => t0 + (reduce ? 0 : (performance.now() - start) / 1000);
    function loop(ts) {
      raf = 0;
      if (!visible || document.hidden) return;
      if (ts - last >= frame - 2) { last = ts; draw(now()); }
      raf = requestAnimationFrame(loop);
    }
    const wake = () => { if (reduce) { draw(now()); return; } if (!raf && visible && !document.hidden) raf = requestAnimationFrame(loop); };
    if ("IntersectionObserver" in window) new IntersectionObserver((es) => { visible = es[es.length - 1].isIntersecting; wake(); }, { rootMargin: "120px 0px" }).observe(canvas);
    else { visible = true; wake(); }
    document.addEventListener("visibilitychange", wake);
    const redraw = () => { if (layout()) { last = -1e9; draw(now(), true); } };
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(redraw);
    if (ready) draw(now(), true);
    return { redraw };
  }
  window.Earth = { create };
})();
window.SCRUMPLE_LAND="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";
