/* earth.js: the home page's earth, a true-colour planet drawn in characters on a fine grid.
 *
 *   Earth.create(element, options) -> { redraw() } | null
 *
 * The element gets two canvases: a WebGL2 one for the planet and a 2D one over it for the
 * payment streams. The planet is drawn in two passes on the GPU:
 *   1. one fragment per character cell (a few tens of thousands): ray-cast the sphere at the
 *      cell centre, sample the satellite textures at a level of detail that matches the cell,
 *      light it (lambert with terrain relief from the elevation map, ocean sun glint, day/night
 *      terminator, golden city lights, drifting procedural clouds, aurora, the atmospheric
 *      rim), and write the cell's colour and the glyph that stands for its brightness.
 *   2. one fragment per device pixel: look the cell up, and stamp its glyph from a glyph atlas
 *      (Martian Mono, rasterised once per layout, ramps sorted by measured ink) in that colour,
 *      over a faint wash of the same colour so the sphere reads as a solid. Off the planet:
 *      a soft halo, halo characters and a field of faint stars.
 * Every frame is cheap (the expensive work is per cell), so it runs at the display rate.
 * It turns slowly on its own and with the scroll position (options.scroll, degrees per pixel),
 * stops while the element is off screen or the tab is hidden, caps the canvas at 2x DPR and
 * ~7 megapixels, and under prefers-reduced-motion draws one frame and holds still.
 *
 * options: geom(W, H) -> { cx, cy, R, cw, ch, font }   placement and character grid, CSS px
 *          lon0 (deg), speed (deg/s), scroll (deg/px), tilt (rad), light [x, y, z] (view space,
 *          y up, z to the viewer), atmo (halo band, radii), stars (0-1), dim (0-1), wash (0-1),
 *          arcs (bool), fps, t0 (s)
 *
 * Textures (assets/img/earth/), downsampled from NASA imagery, public domain:
 *   earth-day.webp     Blue Marble: Next Generation with topography and bathymetry (NASA Earth
 *                      Observatory / Visible Earth), 2048x1024
 *   earth-lights.webp  city lights extracted from NASA's Black Marble "Earth at Night", 2048x1024
 *   earth-bump.webp    elevation (NASA Blue Marble topography), 2048x1024
 *   earth-water.png    land/water mask, 1024x512
 * via the three-globe example images (npm three-globe@2.31.0, MIT; the imagery is NASA's).
 */
(function () {
  "use strict";
  const D2R = Math.PI / 180;
  const reduce = matchMedia("(prefers-reduced-motion: reduce)").matches;
  const clamp = (x, a, b) => (x < a ? a : x > b ? b : x);
  const SRC = (document.currentScript && document.currentScript.src) || location.href;
  const TEX = ["earth-day.webp", "earth-lights.webp", "earth-bump.webp", "earth-water.png"].map((f) => new URL("assets/img/earth/" + f, SRC).href);

  /* the four images, loaded once and shared by every globe on the page */
  let IMGS = null;
  function images() {
    if (!IMGS) IMGS = Promise.all(TEX.map((u) => new Promise((res, rej) => {
      const im = new Image(); im.decoding = "async"; im.onload = () => res(im); im.onerror = rej; im.src = u;
    })));
    return IMGS;
  }

  /* glyph ramps, dark to bright (each re-sorted by measured ink when the atlas is built) */
  const RAMPS = { SEA: "·.:-~=+*", LAND: ".:-=+*xo%#@", CLOUD: ".·:~-=", LIGHT: "·:+*#@", STAR: ".·+*", HALO: ".·:" };
  const AC = 16;

  /* ---------- shaders ---------- */
  const VS = `#version 300 es
void main(){ vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2); gl_Position = vec4(p * 2. - 1., 0., 1.); }`;

  const CELL_FS = (def) => `#version 300 es
precision highp float;
${def}
uniform sampler2D uDay, uLights, uBump, uWater;
uniform vec2 uOrigin, uCell, uCenter, uTilt;
uniform vec3 uL, uH;
uniform float uR, uSpin, uTime, uTexW, uAtmo, uStars, uGain;
out vec4 o;
#define PI 3.14159265
float h21(vec2 p){ vec3 q = fract(vec3(p.xyx) * .1031); q += dot(q, q.yzx + 33.33); return fract((q.x + q.y) * q.z); }
float h31(vec3 q){ q = fract(q * .1031); q += dot(q, q.zyx + 31.32); return fract((q.x + q.y) * q.z); }
float vn(vec3 x){ vec3 i = floor(x), f = fract(x); f = f * f * (3. - 2. * f);
  return mix(mix(mix(h31(i), h31(i + vec3(1,0,0)), f.x), mix(h31(i + vec3(0,1,0)), h31(i + vec3(1,1,0)), f.x), f.y),
             mix(mix(h31(i + vec3(0,0,1)), h31(i + vec3(1,0,1)), f.x), mix(h31(i + vec3(0,1,1)), h31(i + vec3(1,1,1)), f.x), f.y), f.z); }
float fbm(vec3 p){ float s = 0., a = .5; for (int k = 0; k < 5; k++) { s += a * vn(p); p = p * 2.03 + vec3(5.1, 1.3, 7.7); a *= .5; } return s; }
int ramp(int a, int n, float b){ return a + int(clamp(b, 0., .999) * float(n)); }
vec4 G(int g, vec3 c, bool globe){ return vec4(clamp(c, 0., 1.), float(g + (globe ? 128 : 0)) / 255.); }
void main(){
  vec2 ij = floor(gl_FragCoord.xy);
  vec2 c = uOrigin + (ij + .5) * uCell;
  vec2 d = vec2(c.x - uCenter.x, uCenter.y - c.y) / uR;
  float r2 = dot(d, d), rnd = h21(ij);
  if (r2 >= 1.) {
    float r = sqrt(r2);
    if (r < 1. + uAtmo) {
      float f = 1. - (r - 1.) / uAtmo;
      float lit = .25 + .75 * smoothstep(-.35, .85, dot(d / r, normalize(uL.xy + vec2(1e-4))));
      float a = f * f * lit;
      if (a * (.55 + .9 * rnd) > .12) {
        vec3 col = mix(vec3(.24, .46, .92), vec3(.45, .95, .7), f * f * f) * (.3 + .9 * a);
        o = G(ramp(HALO0, HALON, f * f + .25 * (rnd - .5)), col, false); return;
      }
    }
    float s = h21(ij * 1.731 + 17.3);
    if (s > 1. - .02 * uStars) {
      float br = h21(ij + 91.7); br = br * br * br;
      float tw = .6 + .4 * sin(uTime * (.5 + 2.2 * rnd) + rnd * 60.);
      vec3 sc = mix(vec3(.6, .72, 1.), vec3(1., .86, .7), h21(ij + 5.3));
      o = G(ramp(STAR0, STARN, br), sc * (.18 + .8 * br) * tw, false); return;
    }
    o = vec4(0.); return;
  }
  float nz = sqrt(1. - r2);
  vec3 n = vec3(d, nz);
  float wy = d.y * uTilt.x + nz * uTilt.y, wz = -d.y * uTilt.y + nz * uTilt.x;
  float lat = asin(clamp(wy, -1., 1.)), lon = atan(d.x, wz) + uSpin;
  vec2 uv = vec2(fract(lon / (2. * PI) + .5), .5 - lat / PI);
  float cl = max(cos(lat), .06);
  float lod = max(0., log2(uTexW / (2. * PI) * (uCell.x / uR) / max(nz, .15)) - .3);
  vec3 day = textureLod(uDay, uv, lod).rgb;
  float wat = smoothstep(.3, .7, textureLod(uWater, uv, max(0., lod - 1.)).r);
  float lgt = textureLod(uLights, uv, max(0., lod - .5)).r;
  lgt = max(lgt, textureLod(uLights, uv, lod + 1.6).r * 2.2);  // a soft bloom around the brightest metros
  // relief: the elevation gradient, east and north, tilts the normal
  float s = exp2(lod);
  vec2 e1 = vec2(s / uTexW, 0.), e2 = vec2(0., 2. * s / uTexW);
  float h = textureLod(uBump, uv, lod).r;
  float gx = (textureLod(uBump, uv + e1, lod).r - textureLod(uBump, uv - e1, lod).r) / cl;
  float gy = textureLod(uBump, uv - e2, lod).r - textureLod(uBump, uv + e2, lod).r;
  vec3 ax = vec3(0., uTilt.x, uTilt.y);
  vec3 east = normalize(cross(ax, n) + vec3(1e-5)), north = cross(n, east);
  vec3 nb = normalize(n - RELIEF * inversesqrt(s) * (gx * east + gy * north) * (1. - wat));
  float lam = dot(n, uL), lb = dot(nb, uL);
  float dayF = smoothstep(-.10, .22, lam), dif = max(lb, 0.);
  float latd = abs(lat) / PI * 180.;
  // clouds: domain-warped fbm on the sphere, drifting a little faster than the ground
  float lc = lon + uTime * .012;
  vec3 wp = vec3(cos(lat) * sin(lc), sin(lat), cos(lat) * cos(lc));
  vec3 q = wp * 2.4;
  float w = fbm(q + vec3(0., uTime * .006, 0.));
  float cn = fbm(q * 2.1 + 2.4 * w + vec3(uTime * .01, 0., 0.));
  float band = exp(-pow(latd / 9., 2.)) * .55 + exp(-pow((latd - 55.) / 13., 2.)) - exp(-pow((latd - 24.) / 8., 2.)) * .6;
  float cloud = smoothstep(CLOUDT, CLOUDT + .2, cn + .12 * band) * (1. - .7 * smoothstep(74., 88., latd));
  // surface colour: richer than the photograph so it survives being drawn in thin strokes
  float lum = dot(day, vec3(.299, .587, .114));
  vec3 land = mix(vec3(lum), day, 1.45) * vec3(1.03, 1.04, .95) * 1.18;
  float ice = smoothstep(.55, .78, lum) * (1. - wat);
  land = mix(land, vec3(.84, .93, 1.05) * (.6 + .5 * lum), ice);
  float shelf = smoothstep(.09, .28, lum);
  vec3 ocean = mix(vec3(.02, .09, .28) + day * vec3(.36, .7, 1.38), vec3(.08, .5, .6) * (.7 + lum), shelf * .8);
  vec3 surf = mix(land, ocean, wat);
  vec3 col = surf * (.08 + 1.05 * dif) * dayF;
  float hv = max(dot(n, uH), 0.);
  // the sun's glint on open water: a soft sheen, broken into glitter by the swell
  float swell = vn(vec3(lon * 260., lat * 260., uTime * .9));
  float sp = pow(hv, 160.) * (.06 + 1.6 * pow(swell, 5.)) * wat * dayF * (1. - cloud);
  col += sp * vec3(1., .86, .62);
  // the terminator: a warm band, then the night
  float tb = exp(-pow((lam + .02) / .08, 2.));
  col += tb * vec3(.6, .34, .1) * (.15 + .9 * cloud) * .4 * nz;
  float night = 1. - smoothstep(-.16, .05, lam);
  col += surf * .045 * night * vec3(.45, .6, 1.);
  float city = pow(lgt, .75) * night * (1. - .6 * cloud) * (1. - wat * .7);
  vec3 cityC = mix(vec3(1., .52, .14), vec3(1., .93, .7), smoothstep(.45, 1., lgt));
  col += cityC * city * 2.;
  vec3 cc = vec3(1., 1., 1.03) * (.1 + 1.05 * max(lam, 0.)) * dayF + vec3(.035, .045, .08) * (1. - dayF);
  col = mix(col, cc * vec3(.98, .97, .93), cloud * .55);
  // aurora on the night side
  float au = night * exp(-pow((latd - 68.) / 4., 2.)) * smoothstep(.45, .85, vn(vec3(lon * 9., uTime * .35, lat * 4.)));
  col += au * mix(vec3(.15, 1., .55), vec3(.9, .3, .95), smoothstep(66., 72., latd)) * .8;
  // atmosphere: Rayleigh blue at the limb, going teal and money green at the very edge
  float limb = pow(1. - nz, 2.3);
  vec3 rim = mix(vec3(.25, .5, .94), vec3(.45, .95, .7), pow(1. - nz, 7.));
  col = mix(col, rim, clamp(limb * (.2 + 1.05 * smoothstep(-.25, .5, lam)) * .95, 0., .82));
  col = 1. - exp(-col * 1.2 * uGain);
  // the site palette: a touch less photographic. Pull saturation and contrast in a little, warm
  // it toward bone and moss, and quantise the colour lightly so each cell reads as a printed ink
  float pl = dot(col, vec3(.299, .587, .114));
  col = mix(vec3(pl), col, .86);
  col = mix(col, vec3(.5) + (col - vec3(.5)) * .93, .9) * vec3(1.02, 1., .95);
  col = mix(col, floor(col * 9. + .5) / 9., .3);
  float b = dot(col, vec3(.3, .55, .15));
  // brightness is carried by how much ink a glyph has; its colour is carried near full value,
  // so thin strokes still read as sand, forest, sea and ice (on the day side)
  float v = max(col.r, max(col.g, col.b));
  float vt = mix(v, .34 + .66 * sqrt(v), smoothstep(.0, .6, dayF) * VIVID);
  col *= vt / max(v, 1e-3);
  float rel = clamp((lb - lam) * 4., -1., 1.);
  int g;
  if (city > .16 && city * 1.7 > b * .7) g = ramp(LIGHT0, LIGHTN, city * 1.1 + .15 * (rnd - .5));
  else if (au > .25) g = ramp(CLOUD0, CLOUDN, au);
  else if (cloud > .55) g = ramp(CLOUD0, CLOUDN, (cloud - .55) * 1.1 + b * .5 + .2 * (rnd - .5));
  else if (wat > .5) g = ramp(SEA0, SEAN, pow(b, .8) * 1.35 + sp * .5 + .3 * (vn(wp * 90. + vec3(uTime * .3)) - .5) + .16 * (rnd - .5));
  else g = ramp(LAND0, LANDN, b * 1.1 + rel * .5 + h * .3 + .2 * (rnd - .5));
  o = G(g, col, true);
}`;

  const DRAW_FS = `#version 300 es
precision highp float; precision highp int;
uniform sampler2D uCells, uAtlas;
uniform ivec2 uOrig, uCellI;
uniform vec2 uCenter;
uniform vec3 uL;
uniform float uR, uWash, uAtmo, uHgt, uDim;
out vec4 o;
void main(){
  ivec2 p = ivec2(int(gl_FragCoord.x), int(uHgt) - 1 - int(gl_FragCoord.y));
  ivec2 q = p - uOrig, ij = q / uCellI, l = q - ij * uCellI;
  vec4 c = texelFetch(uCells, ij, 0);
  int code = int(c.a * 255. + .5), g = code & 127;
  bool globe = code >= 128;
  float ga = texelFetch(uAtlas, ivec2((g % ${AC}) * uCellI.x + l.x, (g / ${AC}) * uCellI.y + l.y), 0).a;
  vec2 d = vec2(float(p.x) + .5 - uCenter.x, uCenter.y - float(p.y) - .5) / uR;
  float r = length(d);
  float inside = 1. - smoothstep(1. - 1. / uR, 1. + 1. / uR, r);
  float e = max(r - 1., 0.) / uAtmo;
  float lit = .3 + .7 * smoothstep(-.45, .9, dot(d / max(r, 1e-3), normalize(uL.xy + vec2(1e-4))));
  vec3 glow = mix(vec3(.35, .86, .64), vec3(.15, .3, .82), clamp(e * .6, 0., 1.)) * exp(-e * 2.4) * .3 * lit * (1. - inside);
  vec3 rgb = c.rgb * (ga + (globe ? uWash : 0.)) + glow + vec3(.008, .016, .04) * inside;
  float a = max(inside, max(rgb.r, max(rgb.g, rgb.b)));
  o = vec4(rgb * uDim, min(1., a));
}`;

  /* ---------- payment streams ---------- */
  const CITY = {
    nyc: [40.7, -74], lon: [51.5, -0.1], fra: [50.1, 8.7], par: [48.9, 2.3], mad: [40.4, -3.7], lag: [6.5, 3.4], sao: [-23.5, -46.6],
    mex: [19.4, -99.1], sfo: [37.8, -122.4], tor: [43.7, -79.4], nai: [-1.3, 36.8], dxb: [25.2, 55.3], bom: [19.1, 72.9], sin: [1.35, 103.8],
    bog: [4.7, -74.1], jnb: [-26.2, 28], mia: [25.8, -80.2], chi: [41.9, -87.6], dub: [53.3, -6.2], cai: [30, 31.2], bue: [-34.6, -58.4],
    tyo: [35.7, 139.7], hkg: [22.3, 114.2], syd: [-33.9, 151.2], sea: [47.6, -122.3], zur: [47.4, 8.5], ams: [52.4, 4.9], sha: [31.2, 121.5],
    sel: [37.6, 127], lim: [-12, -77], scl: [-33.4, -70.6], ist: [41, 29], ryd: [24.7, 46.7], del: [28.6, 77.2], jkt: [-6.2, 106.8], mel: [-37.8, 145],
  };
  // [from, to, currency]; streams are coloured by currency: $ money green, € cyan, £ gold, ¥ magenta
  const PAIRS = [["nyc","lon","£"],["sfo","fra","€"],["sao","mad","€"],["mex","nyc","$"],["lag","lon","£"],["tor","par","€"],["bog","mia","$"],["nai","dxb","$"],
    ["jnb","fra","€"],["mia","sao","$"],["chi","dub","€"],["lon","dxb","$"],["cai","par","€"],["bue","lag","$"],["nyc","sao","$"],["sfo","nyc","$"],
    ["dxb","bom","$"],["mad","lag","€"],["fra","sin","$"],["sin","tyo","¥"],["hkg","syd","$"],["sea","tyo","¥"],["bom","sin","$"],["sfo","hkg","$"],
    ["zur","nyc","$"],["ams","sha","¥"],["sel","sfo","$"],["lim","mia","$"],["scl","mad","€"],["ist","fra","€"],["ryd","lon","£"],["del","dxb","$"],
    ["jkt","sin","$"],["mel","hkg","$"],["lon","tor","$"],["chi","mex","$"],["sha","sel","¥"],["par","nai","€"]];
  const CUR = { "$": [93, 203, 131], "€": [92, 210, 255], "£": [245, 198, 107], "¥": [240, 139, 216] };
  const BLOCKED = new Set([3, 10, 17, 25, 31]);
  const geo = (la, lo) => { const a = la * D2R, b = lo * D2R; return [Math.cos(a) * Math.sin(b), Math.sin(a), Math.cos(a) * Math.cos(b)]; };
  const fr = (x) => x - Math.floor(x);
  function buildArcs() {
    return PAIRS.map(([a, b, cur], k) => {
      const A = geo(...CITY[a]), B = geo(...CITY[b]);
      const om = Math.acos(clamp(A[0] * B[0] + A[1] * B[1] + A[2] * B[2], -1, 1)), so = Math.sin(om);
      const n = 56, pts = new Float32Array((n + 1) * 3), hgt = 0.03 + om * 0.1;
      for (let i = 0; i <= n; i++) {
        const t = i / n, s1 = Math.sin((1 - t) * om) / so, s2 = Math.sin(t * om) / so, alt = 1 + hgt * Math.sin(Math.PI * t);
        pts[i * 3] = (A[0] * s1 + B[0] * s2) * alt; pts[i * 3 + 1] = (A[1] * s1 + B[1] * s2) * alt; pts[i * 3 + 2] = (A[2] * s1 + B[2] * s2) * alt;
      }
      return { pts, n, A, B, cur, rgb: CUR[cur], blocked: BLOCKED.has(k), phase: fr(Math.sin(k * 12.9898) * 43758.5453), speed: 0.07 + 0.06 * fr(Math.sin(k * 78.233) * 43758.5453) };
    });
  }

  /* ---------- GL helpers ---------- */
  function program(gl, fs) {
    const mk = (type, src) => { const s = gl.createShader(type); gl.shaderSource(s, src); gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s)); return s; };
    const p = gl.createProgram();
    gl.attachShader(p, mk(gl.VERTEX_SHADER, VS)); gl.attachShader(p, mk(gl.FRAGMENT_SHADER, fs)); gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p));
    const u = {}, n = gl.getProgramParameter(p, gl.ACTIVE_UNIFORMS);
    for (let i = 0; i < n; i++) { const name = gl.getActiveUniform(p, i).name; u[name] = gl.getUniformLocation(p, name); }
    return { p, u };
  }
  function texture(gl, src, mip, wrapS) {
    const t = gl.createTexture();
    gl.bindTexture(gl.TEXTURE_2D, t);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, src);
    if (mip) gl.generateMipmap(gl.TEXTURE_2D);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, mip ? gl.LINEAR_MIPMAP_LINEAR : gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, mip ? gl.LINEAR : gl.NEAREST);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, wrapS || gl.CLAMP_TO_EDGE);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    return t;
  }

  /* the glyph atlas: AC glyphs a row, each in a cell of exactly cw x ch device pixels */
  function atlas(cw, ch, fontPx) {
    const order = [" "], def = [];
    const cv = document.createElement("canvas"), all = Object.values(RAMPS).join("") + " ";
    const rows = Math.ceil((all.length + 1) / AC);
    cv.width = AC * cw; cv.height = rows * ch;
    const c = cv.getContext("2d", { willReadFrequently: true });
    c.font = `500 ${fontPx}px "Martian Mono", ui-monospace, monospace`;
    c.textAlign = "center"; c.textBaseline = "middle"; c.fillStyle = "#fff";
    // measure each glyph's ink, so every ramp runs from least to most ink in this font
    const ink = (chr) => { c.clearRect(0, 0, cw, ch); c.fillText(chr, cw / 2, ch / 2 + 0.5); const d = c.getImageData(0, 0, cw, ch).data; let s = 0; for (let i = 3; i < d.length; i += 4) s += d[i]; return s; };
    for (const [k, r] of Object.entries(RAMPS)) {
      const g = [...r].map((chr) => [chr, ink(chr)]).sort((a, b) => a[1] - b[1]).map((x) => x[0]);
      def.push(`#define ${k}0 ${order.length}`, `#define ${k}N ${g.length}`);
      order.push(...g);
    }
    c.clearRect(0, 0, cv.width, cv.height);
    order.forEach((chr, i) => c.fillText(chr, (i % AC) * cw + cw / 2, Math.floor(i / AC) * ch + ch / 2 + 0.5));
    return { cv, def: def.join("\n") };
  }

  /* ---------- one globe ---------- */
  function create(el, o) {
    if (!el) return null;
    const glc = document.createElement("canvas"), fx = document.createElement("canvas");
    glc.className = "earth-gl"; fx.className = "earth-fx";
    el.append(glc, fx);
    const gl = glc.getContext("webgl2", { premultipliedAlpha: true, antialias: false, alpha: true, powerPreference: "high-performance" });
    if (!gl) { el.classList.add("earth-off"); return null; }
    const ctx = fx.getContext("2d");
    const arcs = o.arcs ? buildArcs() : [];
    const tilt = o.tilt ?? 0.35, ct = Math.cos(tilt), st = Math.sin(tilt);
    const L = (() => { const v = o.light || [0.55, 0.45, 0.7]; const l = Math.hypot(...v); return v.map((x) => x / l); })();
    const Hh = (() => { const v = [L[0], L[1], L[2] + 1]; const l = Math.hypot(...v); return v.map((x) => x / l); })();
    let tex = null, cellP = null, drawP = null, atl = null, cellTex = null, fbo = null, atlasKey = "";
    let W = 0, H = 0, dpr = 1, fdpr = 1, g = null, cwd = 0, chd = 0, ox = 0, oy = 0, cols = 0, rows = 0, ready = false;

    function layout() {
      W = el.clientWidth; H = el.clientHeight;
      if (!W || !H) return false;
      dpr = Math.min(2, window.devicePixelRatio || 1);
      const MAXPX = 7.2e6; if (W * H * dpr * dpr > MAXPX) dpr = Math.max(1, Math.sqrt(MAXPX / (W * H)));
      glc.width = Math.round(W * dpr); glc.height = Math.round(H * dpr);
      // the streams are thin glowing lines: 1.5x is plenty, and a quarter fewer pixels to clear each frame
      fdpr = Math.min(dpr, 1.5); fx.width = Math.round(W * fdpr); fx.height = Math.round(H * fdpr);
      g = o.geom(W, H);
      cwd = Math.max(3, Math.round(g.cw * dpr)); chd = Math.max(5, Math.round(g.ch * dpr));
      const cxd = g.cx * dpr, cyd = g.cy * dpr;
      ox = Math.round(((cxd - cwd / 2) % cwd + cwd) % cwd) - cwd; oy = Math.round(((cyd - chd / 2) % chd + chd) % chd) - chd;
      cols = Math.ceil((glc.width - ox) / cwd); rows = Math.ceil((glc.height - oy) / chd);
      if (!tex) return true;
      const key = `${cwd}x${chd}@${g.font * dpr}`;
      if (key !== atlasKey) {
        atlasKey = key;
        const A = atlas(cwd, chd, g.font * dpr);
        if (atl) gl.deleteTexture(atl);
        atl = texture(gl, A.cv, false);
        const def = `${A.def}\n#define RELIEF ${(o.relief ?? 7).toFixed(2)}\n#define CLOUDT ${(o.cloudT ?? 0.6).toFixed(3)}\n#define VIVID ${(o.vivid ?? 1).toFixed(2)}`;
        if (cellP) gl.deleteProgram(cellP.p);
        cellP = program(gl, CELL_FS(def));
      }
      if (cellTex) gl.deleteTexture(cellTex);
      cellTex = gl.createTexture(); gl.bindTexture(gl.TEXTURE_2D, cellTex);
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, cols, rows, 0, gl.RGBA, gl.UNSIGNED_BYTE, null);
      for (const [k, v] of [[gl.TEXTURE_MIN_FILTER, gl.NEAREST], [gl.TEXTURE_MAG_FILTER, gl.NEAREST], [gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE], [gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE]]) gl.texParameteri(gl.TEXTURE_2D, k, v);
      if (!fbo) fbo = gl.createFramebuffer();
      gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, cellTex, 0);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      return true;
    }

    function spinAt(t) { return (o.lon0 ?? 0) - t * (o.speed ?? 2) - (reduce ? 0 : (window.scrollY || 0) * (o.scroll ?? 0)); }

    function drawGL(t, lon0) {
      // pass 1: one fragment per character cell
      gl.bindFramebuffer(gl.FRAMEBUFFER, fbo);
      gl.viewport(0, 0, cols, rows);
      gl.useProgram(cellP.p);
      const u = cellP.u;
      [tex.day, tex.lights, tex.bump, tex.water].forEach((tx, i) => { gl.activeTexture(gl.TEXTURE0 + i); gl.bindTexture(gl.TEXTURE_2D, tx); });
      gl.uniform1i(u.uDay, 0); gl.uniform1i(u.uLights, 1); gl.uniform1i(u.uBump, 2); gl.uniform1i(u.uWater, 3);
      gl.uniform2f(u.uOrigin, ox, oy); gl.uniform2f(u.uCell, cwd, chd); gl.uniform2f(u.uCenter, g.cx * dpr, g.cy * dpr); gl.uniform2f(u.uTilt, ct, st);
      gl.uniform3f(u.uL, L[0], L[1], L[2]); gl.uniform3f(u.uH, Hh[0], Hh[1], Hh[2]);
      gl.uniform1f(u.uR, g.R * dpr); gl.uniform1f(u.uSpin, lon0 * D2R); gl.uniform1f(u.uTime, t); gl.uniform1f(u.uTexW, 2048);
      gl.uniform1f(u.uAtmo, o.atmo ?? 0.05); gl.uniform1f(u.uStars, o.stars ?? 1); gl.uniform1f(u.uGain, o.gain ?? 1.25);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
      // pass 2: every pixel stamps its cell's glyph
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      gl.viewport(0, 0, glc.width, glc.height);
      gl.useProgram(drawP.p);
      const v = drawP.u;
      gl.activeTexture(gl.TEXTURE0); gl.bindTexture(gl.TEXTURE_2D, cellTex);
      gl.activeTexture(gl.TEXTURE1); gl.bindTexture(gl.TEXTURE_2D, atl);
      gl.uniform1i(v.uCells, 0); gl.uniform1i(v.uAtlas, 1);
      gl.uniform2i(v.uOrig, ox, oy); gl.uniform2i(v.uCellI, cwd, chd);
      gl.uniform2f(v.uCenter, g.cx * dpr, g.cy * dpr); gl.uniform3f(v.uL, L[0], L[1], L[2]);
      gl.uniform1f(v.uR, g.R * dpr); gl.uniform1f(v.uWash, o.wash ?? 0.1); gl.uniform1f(v.uAtmo, (o.glow ?? 0.12) * 1); gl.uniform1f(v.uHgt, glc.height); gl.uniform1f(v.uDim, o.dim ?? 1);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    }

    /* the payment streams, over the planet: great-circle arcs that lift off the surface */
    const P = new Float32Array(57 * 4);
    let pc = 1, ps = 0;
    function project(x, y, z, out, k) {
      const c = pc, s = ps;
      const wx = x * c - z * s, wz = x * s + z * c;
      const vy = y * ct - wz * st, vz = y * st + wz * ct;
      out[k] = g.cx + wx * g.R; out[k + 1] = g.cy - vy * g.R; out[k + 2] = vz; out[k + 3] = wx * wx + vy * vy > 1 || vz > 0 ? 1 : 0;
    }
    // the glow at a payment's head, pre-rendered once per colour
    const SPR = {};
    function sprite(cur) {
      if (SPR[cur]) return SPR[cur];
      const [r, gg, b] = CUR[cur], c = document.createElement("canvas"); c.width = c.height = 36;
      const x = c.getContext("2d"), gr = x.createRadialGradient(18, 18, 0, 18, 18, 18);
      gr.addColorStop(0, "rgba(255,255,255,0.9)"); gr.addColorStop(0.3, `rgba(${r},${gg},${b},0.5)`); gr.addColorStop(1, `rgba(${r},${gg},${b},0)`);
      x.fillStyle = gr; x.fillRect(0, 0, 36, 36);
      return (SPR[cur] = c);
    }
    function drawArcs(t, lon0) {
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.clearRect(0, 0, fx.width, fx.height);
      if (!arcs.length) return;
      ctx.setTransform(fdpr, 0, 0, fdpr, 0, 0);
      ctx.globalCompositeOperation = "lighter";
      ctx.lineCap = "round";
      ctx.font = `500 ${Math.max(9, Math.round(g.R / 60))}px "Martian Mono", ui-monospace, monospace`;
      ctx.textAlign = "center"; ctx.textBaseline = "middle";
      const dim = o.dim ?? 1;
      pc = Math.cos(lon0 * D2R); ps = Math.sin(lon0 * D2R);
      for (const a of arcs) {
        const n = a.n, [r, gg, b] = a.rgb;
        for (let i = 0; i <= n; i++) project(a.pts[i * 3], a.pts[i * 3 + 1], a.pts[i * 3 + 2], P, i * 4);
        let any = false; for (let i = 0; i <= n; i += 4) if (P[i * 4 + 3]) { any = true; break; }
        if (!any) continue;
        const cyc = t * a.speed + a.phase, ph = fr(cyc) * 1.4, round = Math.floor(cyc);
        const block = a.blocked && round % 2 === 0;
        // the route: a faint line with ledger ticks every few points
        ctx.strokeStyle = `rgba(${r},${gg},${b},${(0.13 * dim).toFixed(3)})`; ctx.lineWidth = 0.8;
        ctx.beginPath(); let on = false;
        for (let i = 0; i <= n; i++) { const k = i * 4; if (P[k + 3]) { on ? ctx.lineTo(P[k], P[k + 1]) : ctx.moveTo(P[k], P[k + 1]); on = true; } else on = false; }
        ctx.stroke();
        ctx.fillStyle = `rgba(${r},${gg},${b},${(0.3 * dim).toFixed(3)})`;
        for (let i = 4; i < n; i += 5) { const k = i * 4; if (P[k + 3]) ctx.fillRect(P[k] - 0.6, P[k + 1] - 0.6, 1.2, 1.2); }
        // the payment: a comet along the route, with its currency riding at the head
        if (ph <= 1.04) {
          const head = Math.min(1, ph), tail = Math.max(0, ph - 0.3), i0 = Math.floor(tail * n), i1 = Math.floor(head * n);
          // the trail in a few strokes, each brighter and wider towards the head
          const span = Math.max(1, i1 - i0), CH = 5;
          for (let c = 0; c < CH; c++) {
            const a0 = i0 + Math.floor(span * c / CH), a1 = i0 + Math.floor(span * (c + 1) / CH);
            if (a1 <= a0) continue;
            const f = (c + 1) / CH, red = block ? clamp((a1 / n - 0.7) / 0.3, 0, 1) : 0;
            ctx.strokeStyle = `rgba(${Math.round(r + (255 - r) * red)},${Math.round(gg + (92 - gg) * red)},${Math.round(b + (97 - b) * red)},${((0.05 + 0.85 * f * f) * dim).toFixed(3)})`;
            ctx.lineWidth = 0.7 + 1.9 * f;
            ctx.beginPath(); let on2 = false;
            for (let i = a0; i <= a1; i++) { const k = i * 4; if (P[k + 3]) { on2 ? ctx.lineTo(P[k], P[k + 1]) : ctx.moveTo(P[k], P[k + 1]); on2 = true; } else on2 = false; }
            ctx.stroke();
          }
          const k = i1 * 4;
          if (ph < 1 && P[k + 3]) {
            const x = P[k], y = P[k + 1];
            ctx.globalAlpha = dim; ctx.drawImage(sprite(a.cur), x - 9, y - 9, 18, 18); ctx.globalAlpha = 1;
            ctx.fillStyle = `rgba(${r},${gg},${b},${(0.95 * dim).toFixed(3)})`;
            ctx.fillText(a.cur, x, y - 11);
          }
        }
        // the ends; on arrival a ring, or for a blocked payment a small clay BLOCK
        for (const [E, end] of [[a.A, 0], [a.B, 1]]) {
          project(E[0], E[1], E[2], P, 0);
          if (P[2] <= 0.04) continue;
          const arrive = end ? clamp(1 - Math.abs(ph - 1.02) * 7, 0, 1) : 0, x = P[0], y = P[1], fade = Math.min(1, P[2] * 4) * dim;
          ctx.fillStyle = `rgba(${r},${gg},${b},${((0.55 + 0.45 * arrive) * fade).toFixed(3)})`;
          ctx.beginPath(); ctx.arc(x, y, 1.7, 0, Math.PI * 2); ctx.fill();
          if (end && block && ph > 0.95 && ph < 1.38) {
            const k2 = clamp((1.38 - ph) / 0.3, 0, 1) * fade;
            ctx.strokeStyle = `rgba(221,111,76,${(0.8 * k2).toFixed(3)})`; ctx.lineWidth = 1;
            ctx.beginPath(); ctx.arc(x, y, 4 + 3 * (1 - k2), 0, Math.PI * 2); ctx.stroke();
            ctx.fillStyle = `rgba(236,144,115,${(0.95 * k2).toFixed(3)})`;
            ctx.fillText("BLOCK", x, y - 13);
          } else if (arrive > 0) {
            ctx.strokeStyle = `rgba(${r},${gg},${b},${(0.6 * arrive * fade).toFixed(3)})`; ctx.lineWidth = 1;
            ctx.beginPath(); ctx.arc(x, y, 3 + 9 * (1 - arrive), 0, Math.PI * 2); ctx.stroke();
          }
        }
      }
      ctx.globalCompositeOperation = "source-over";
    }

    function draw(t) {
      if (!ready) return;
      const lon0 = spinAt(t);
      drawGL(t, lon0);
      drawArcs(t, lon0);
    }

    /* the loop: capped, and only while the element is on screen and the tab is visible */
    const t0 = o.t0 ?? 0, start = performance.now();
    let frame = 1000 / (o.fps ?? 60), ema = 0, seen = 0;
    let visible = false, raf = 0, last = -1e9;
    const now = () => t0 + (reduce ? 0 : (performance.now() - start) / 1000);
    function loop(ts) {
      raf = 0;
      if (!visible || document.hidden) return;
      if (ts - last >= frame - 2) {
        // a governor: if the device cannot hold the cap, settle at 30 fps rather than stutter
        if (last > 0 && ts - last < 250) { ema = ema ? ema * 0.95 + (ts - last) * 0.05 : ts - last; if (++seen > 90 && ema > 26 && frame < 33) frame = 1000 / 30; }
        last = ts; draw(now());
      }
      raf = requestAnimationFrame(loop);
    }
    const wake = () => { if (!ready) return; if (reduce) { draw(now()); return; } if (!raf && visible && !document.hidden) raf = requestAnimationFrame(loop); };
    if ("IntersectionObserver" in window) new IntersectionObserver((es) => { visible = es[es.length - 1].isIntersecting; wake(); }, { rootMargin: "120px 0px" }).observe(el);
    else visible = true;
    document.addEventListener("visibilitychange", wake);

    const fontReady = document.fonts && document.fonts.load ? Promise.race([document.fonts.load('500 12px "Martian Mono"'), new Promise((r) => setTimeout(r, 1500))]).catch(() => {}) : Promise.resolve();
    Promise.all([images(), fontReady]).then(([ims]) => {
      try {
        tex = { day: texture(gl, ims[0], true, gl.REPEAT), lights: texture(gl, ims[1], true, gl.REPEAT), bump: texture(gl, ims[2], true, gl.REPEAT), water: texture(gl, ims[3], true, gl.REPEAT) };
        drawP = program(gl, DRAW_FS);
        ready = layout();
      } catch (e) { el.classList.add("earth-off"); if (window.console) console.warn("earth:", e); return; }
      if (ready) { draw(now()); el.classList.add("earth-on"); }
      wake();
    }).catch(() => el.classList.add("earth-off"));

    const redraw = () => { if (!tex) return; ready = layout(); if (ready) { last = -1e9; draw(now()); wake(); } };
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => { atlasKey = ""; redraw(); });
    return { redraw };
  }
  window.Earth = { create };
})();
