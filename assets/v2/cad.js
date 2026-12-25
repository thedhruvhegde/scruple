/* Scrumple drawings: a small orthographic 3D line renderer on canvas, and the five scenes drawn with it.
   Everything is drawn from data in the page or in /assets/v2/data. Numbers in the drawings are balloons;
   their names live in the HTML legend beside each drawing, so words never sit on top of line work. */
(function(){
  "use strict";
  var RM = matchMedia("(prefers-reduced-motion: reduce)").matches;
  var TAU = Math.PI * 2, RAD = Math.PI / 180;
  var MONO = '"Fragment Mono",ui-monospace,Menlo,monospace', SANS = 'Poppins,Helvetica,Arial,sans-serif';
  var C = {mint:"169,226,193", gold:"235,203,134", red:"255,156,126", white:"255,255,255"};
  function rgba(c, a){ return "rgba(" + (C[c] || c) + "," + a + ")"; }
  function clamp(v, a, b){ return v < a ? a : v > b ? b : v; }
  function ease(k){ k = clamp(k, 0, 1); return 1 - Math.pow(1 - k, 4); }
  function inout(k){ k = clamp(k, 0, 1); return k < .5 ? 4*k*k*k : 1 - Math.pow(-2*k + 2, 3) / 2; }
  function money(n){ return "$" + n.toLocaleString("en-US", {minimumFractionDigits:2, maximumFractionDigits:2}); }

  /* ---------- Kit: camera and primitives ---------- */
  function Kit(ctx){ this.c = ctx; this.labels = []; }
  Kit.prototype.cam = function(yaw, pitch, s, cx, cy){
    this.ca = Math.cos(yaw * RAD); this.sa = Math.sin(yaw * RAD); this.cp = Math.cos(pitch * RAD); this.sp = Math.sin(pitch * RAD);
    this.s = s; this.cx = cx; this.cy = cy;
  };
  Kit.prototype.p = function(x, y, z){
    return [this.cx + this.s * (x * this.ca - y * this.sa), this.cy + this.s * ((x * this.sa + y * this.ca) * this.sp - z * this.cp)];
  };
  Kit.prototype.poly = function(ps, fill, stroke, lw, open){
    var c = this.c; c.beginPath();
    for(var i = 0; i < ps.length; i++){ var q = this.p(ps[i][0], ps[i][1], ps[i][2] || 0); if(i) c.lineTo(q[0], q[1]); else c.moveTo(q[0], q[1]); }
    if(!open) c.closePath();
    if(fill){ c.fillStyle = fill; c.fill(); }
    if(stroke){ c.strokeStyle = stroke; c.lineWidth = lw || 1; c.stroke(); }
  };
  Kit.prototype.line = function(a, b, stroke, lw, dash){ var c = this.c; if(dash) c.setLineDash(dash); this.poly([a, b], null, stroke, lw, true); if(dash) c.setLineDash([]); };
  var TONES = {
    graphite:["#3B4C45", "#27352F", "#1B2622"], dark:["#263530", "#1B2823", "#15201C"], light:["#F1F0E7", "#C5C9BD", "#98A196"],
    mint:["#A9E2C1", "#57A380", "#2F6B50"], gold:["#EBCB86", "#BE9A52", "#856A37"], red:["#FF9C7E", "#CF6145", "#8F3D29"], paper:["#F4F0E6", "#CFCABB", "#A9A493"],
    pine:["#34805F", "#225E47", "#174434"], slate:["#50707E", "#334953", "#263840"]
  };
  /* An axis-aligned box. Only the top and the two near faces can be seen from this camera. */
  Kit.prototype.box = function(x, y, z, w, d, h, tone, o){
    o = o || {}; var t = TONES[tone || "graphite"], c = this.c, st = o.stroke || rgba("white", .42), lw = o.lw || .9;
    if(o.a !== undefined){ if(o.a <= .01) return; c.save(); c.globalAlpha *= o.a; }
    if(h > .05){
      this.poly([[x, y+d, z], [x+w, y+d, z], [x+w, y+d, z+h], [x, y+d, z+h]], o.left || t[1], st, lw);
      this.poly([[x+w, y+d, z], [x+w, y, z], [x+w, y, z+h], [x+w, y+d, z+h]], o.right || t[2], st, lw);
    }
    this.poly([[x, y, z+h], [x+w, y, z+h], [x+w, y+d, z+h], [x, y+d, z+h]], o.top || t[0], st, lw);
    if(o.a !== undefined) c.restore();
  };
  /* Draw flat 2D artwork on a face, in world units. face: top | left (faces the viewer, reads along x) | right */
  Kit.prototype.on = function(face, x, y, z, fn){
    var c = this.c, o = this.p(x, y, z), u, v;
    if(face === "top"){ u = this.p(x+1, y, z); v = this.p(x, y+1, z); }
    else if(face === "left"){ u = this.p(x+1, y, z); v = this.p(x, y, z-1); }
    else { u = this.p(x, y-1, z); v = this.p(x, y, z-1); }
    c.save(); c.transform(u[0]-o[0], u[1]-o[1], v[0]-o[0], v[1]-o[1], o[0], o[1]); fn(c); c.restore();
  };
  function T(c, s, x, y, size, col, font, align){ c.font = "400 " + size + "px " + (font || MONO); c.fillStyle = col; c.textAlign = align || "left"; c.textBaseline = "alphabetic"; c.fillText(s, x, y); }
  function R(c, x, y, w, h, fill, stroke, lw){ if(fill){ c.fillStyle = fill; c.fillRect(x, y, w, h); } if(stroke){ c.strokeStyle = stroke; c.lineWidth = lw || .7; c.strokeRect(x, y, w, h); } }
  /* Soft pool of light or shade on the floor */
  Kit.prototype.glow = function(x, y, z, r, col, a){
    var c = this.c, q = this.p(x, y, z), g = c.createRadialGradient(0, 0, 0, 0, 0, r * this.s);
    g.addColorStop(0, rgba(col, a)); g.addColorStop(1, rgba(col, 0));
    c.save(); c.translate(q[0], q[1]); c.scale(1, this.sp + .1); c.fillStyle = g; c.beginPath(); c.arc(0, 0, r * this.s, 0, TAU); c.fill(); c.restore();
  };
  Kit.prototype.floor = function(x0, y0, x1, y1, step, a){
    var x, y, col = rgba("white", a || .055);
    for(x = x0; x <= x1 + .1; x += step) this.line([x, y0, 0], [x, y1, 0], col, .7);
    for(y = y0; y <= y1 + .1; y += step) this.line([x0, y, 0], [x1, y, 0], col, .7);
    var s = this, m = rgba("white", .4);
    [[x0,y0],[x1,y0],[x0,y1],[x1,y1]].forEach(function(p){ s.line([p[0]-7, p[1], 0], [p[0]+7, p[1], 0], m, .9); s.line([p[0], p[1]-7, 0], [p[0], p[1]+7, 0], m, .9); });
  };
  /* Dimension line on the floor or in the air, with end ticks. The value is in the legend. */
  Kit.prototype.dim = function(a, b, tick){
    var col = rgba("white", .38), t = tick || [0, 6, 0];
    this.line(a, b, col, .8);
    this.line([a[0]-t[0], a[1]-t[1], a[2]-t[2]], [a[0]+t[0], a[1]+t[1], a[2]+t[2]], col, .8);
    this.line([b[0]-t[0], b[1]-t[1], b[2]-t[2]], [b[0]+t[0], b[1]+t[1], b[2]+t[2]], col, .8);
  };
  /* Routes: a groove, and packets that leave a motion-blur trail */
  function sample(path, k){
    var L = 0, i, seg = []; for(i = 1; i < path.length; i++){ var d = Math.hypot(path[i][0]-path[i-1][0], path[i][1]-path[i-1][1], (path[i][2]||0)-(path[i-1][2]||0)); seg.push(d); L += d; }
    var t = clamp(k, 0, 1) * L; for(i = 0; i < seg.length; i++){ if(t <= seg[i] || i === seg.length - 1){ var f = seg[i] ? t / seg[i] : 0, a = path[i], b = path[i+1]; return [a[0]+(b[0]-a[0])*f, a[1]+(b[1]-a[1])*f, (a[2]||0)+((b[2]||0)-(a[2]||0))*f]; } t -= seg[i]; }
  }
  function smooth(path, r){ /* round the corners of a floor route */
    var out = [path[0]]; for(var i = 1; i < path.length - 1; i++){ var a = path[i-1], b = path[i], e = path[i+1];
      var la = Math.hypot(b[0]-a[0], b[1]-a[1]), lb = Math.hypot(e[0]-b[0], e[1]-b[1]), q = Math.min(r, la/2, lb/2);
      var p1 = [b[0]-(b[0]-a[0])/la*q, b[1]-(b[1]-a[1])/la*q], p2 = [b[0]+(e[0]-b[0])/lb*q, b[1]+(e[1]-b[1])/lb*q];
      for(var j = 0; j <= 8; j++){ var t = j/8, u = 1-t; out.push([u*u*p1[0]+2*u*t*b[0]+t*t*p2[0], u*u*p1[1]+2*u*t*b[1]+t*t*p2[1], b[2]||0]); } }
    out.push(path[path.length-1]); return out;
  }
  Kit.prototype.route = function(path, k, col, a){
    k = k === undefined ? 1 : k; var n = Math.max(2, Math.ceil(46 * k)), ps = []; for(var i = 0; i <= n; i++) ps.push(sample(path, k * i / n));
    this.poly(ps, null, rgba("white", .07), 9 * this.s, true); this.poly(ps, null, rgba(col || "white", a || .34), 1, true);
  };
  Kit.prototype.packet = function(path, k, col, size){
    if(k <= 0 || k >= 1) return; var c = this.c, N = 16, len = .16, prev = null, i; size = size || 4; col = col || "mint";
    c.save(); c.lineCap = "round";
    for(i = N; i >= 0; i--){ var q = sample(path, Math.max(0, k - len * i / N)); q = this.p(q[0], q[1], (q[2]||0) + 3);
      if(prev){ var f = 1 - i / N; c.strokeStyle = rgba(col, .75 * f * f); c.lineWidth = (.6 + size * 1.5 * f) * this.s; c.beginPath(); c.moveTo(prev[0], prev[1]); c.lineTo(q[0], q[1]); c.stroke(); } prev = q; }
    var g = c.createRadialGradient(prev[0], prev[1], 0, prev[0], prev[1], size * 4 * this.s); g.addColorStop(0, rgba(col, .55)); g.addColorStop(1, rgba(col, 0));
    c.fillStyle = g; c.beginPath(); c.arc(prev[0], prev[1], size * 4 * this.s, 0, TAU); c.fill();
    c.fillStyle = "#fff"; c.beginPath(); c.arc(prev[0], prev[1], size * .72 * this.s, 0, TAU); c.fill(); c.restore();
  };
  /* Numbered balloon on a leader. dx, dy are screen offsets, so it stays put as the drawing turns. */
  Kit.prototype.balloon = function(n, at, dx, dy, a, col){
    if(a <= .01) return; var c = this.c, q = this.p(at[0], at[1], at[2]), r = this.br || 11, x = q[0] + dx * this.u, y = q[1] + dy * this.u;
    c.save(); c.globalAlpha *= a; var d = Math.hypot(x - q[0], y - q[1]) || 1;
    c.strokeStyle = rgba("white", .5); c.lineWidth = .9; c.beginPath(); c.moveTo(q[0], q[1]); c.lineTo(x - (x-q[0])/d*r, y - (y-q[1])/d*r); c.stroke();
    c.fillStyle = "#fff"; c.beginPath(); c.arc(q[0], q[1], 2, 0, TAU); c.fill();
    c.fillStyle = "#0C1714"; c.strokeStyle = rgba(col || "white", .85); c.lineWidth = 1; c.beginPath(); c.arc(x, y, r, 0, TAU); c.fill(); c.stroke();
    c.font = "400 " + r + "px " + MONO; c.fillStyle = "#fff"; c.textAlign = "center"; c.textBaseline = "middle"; c.fillText(n, x, y + .5); c.restore();
    this.labels.push({n:n, x:x-r, y:y-r, w:r*2, h:r*2});
  };

  /* ---------- Parts ---------- */
  var DOCS = [["EMAIL", "red"], ["INVOICE"], ["PURCHASE ORDER"], ["GOODS RECEIPT"], ["VENDOR RECORD"]];
  function sheetArt(c, w, d, i, hot){
    var ink = "rgba(18,24,22,", t = DOCS[i][0]; R(c, 0, 0, w, d, hot ? "#F6D8CC" : "#F2EFE8");
    c.fillStyle = ink + ".5)";
    if(i === 0){ [0,1,2,3].forEach(function(k){ R(c, 6, 10 + k*7, w - 12 - (k % 2) * 18, 1.4, ink + ".28)"); }); }
    else if(i === 1){ [0,1,2].forEach(function(k){ R(c, 6, 10 + k*8, 34, 1.4, ink + ".28)"); R(c, w - 24, 10 + k*8, 18, 1.4, ink + ".5)"); }); R(c, w - 24, 35, 18, 2.6, ink + ".85)"); }
    else if(i === 2 || i === 3){ for(var k = 0; k < 4; k++){ R(c, 6, 8 + k*8, w - 12, 8, null, ink + ".28)", .5); } R(c, w * .55, 8, .5, 32, ink + ".28)"); if(i === 3){ c.strokeStyle = "#2F7A57"; c.lineWidth = 1.4; [0,1].forEach(function(k){ c.beginPath(); c.moveTo(w*.66, 12+k*8); c.lineTo(w*.7, 14.5+k*8); c.lineTo(w*.78, 9.8+k*8); c.stroke(); }); } }
    else { c.beginPath(); c.arc(15, 20, 8, 0, TAU); c.strokeStyle = ink + ".4)"; c.lineWidth = .8; c.stroke(); [0,1,2].forEach(function(k){ R(c, 30, 13 + k*7, w - 38 - k*8, 1.4, ink + ".3)"); }); }
    T(c, t, 6, d - 6, 7.2, "#12352A");
  }
  function sheet(K, x, y, z, w, d, i, a, hot){
    K.box(x, y, z, w, d, 2, "paper", {a:a, stroke:"rgba(20,24,22,.65)"});
    if(a > .02){ K.c.save(); K.c.globalAlpha *= a; K.on("top", x, y, z + 2, function(c){ sheetArt(c, w, d, i, hot); }); K.c.restore(); }
  }
  function agent(K, x, y, w, h, t, a, live){
    if(a <= .01) return; var c = K.c; c.save(); c.globalAlpha *= a;
    K.box(x - 5, y - 5, 0, w + 10, w + 10, 5, "dark"); K.box(x, y, 5, w, w, h, "pine");
    K.on("left", x, y + w, 5 + h, function(c){
      R(c, 7, 8, w - 14, h * .46, "#0D0F10", rgba("white", .3));
      for(var i = 0; i < 5; i++){ var l = (w - 26) * (.45 + .5 * Math.abs(Math.sin(i * 2.1 + Math.floor(t * 3 + i) * .9))); R(c, 12, 14 + i * (h * .46 - 10) / 5, l, 1.8, rgba(i === Math.floor(t * 3) % 5 ? "mint" : "white", i === Math.floor(t * 3) % 5 ? .95 : .3)); }
      for(i = 0; i < 6; i++) R(c, 9 + i * 7, h - 14, 4, 4, rgba("mint", live && (Math.floor(t * 6) + i) % 3 === 0 ? .95 : .2));
    });
    K.on("right", x + w, y + w, 5 + h, function(c){ for(var i = 0; i < 9; i++) R(c, 10, 12 + i * (h - 24) / 9, w - 20, 1.6, "rgba(0,0,0,.55)", rgba("white", .1), .4); });
    /* chip */
    K.box(x + w*.2, y + w*.2, 5 + h, w*.6, w*.6, 5, "dark"); K.box(x + w*.32, y + w*.32, 10 + h, w*.36, w*.36, 3, "mint", {stroke:rgba("white", .7)});
    for(var i = 0; i < 5; i++){ var q = x + w*.25 + i * w * .11; K.line([q, y + w*.8, 7 + h], [q, y + w*.92, 5 + h], rgba("white", .5), .9); K.line([x + w*.8, y + w*.25 + i * w*.11, 7 + h], [x + w*.92, y + w*.25 + i * w*.11, 5 + h], rgba("white", .5), .9); }
    c.restore();
  }
  function screen(K, x, y, z, w, h, a, art){ /* an upright screen facing the viewer */
    if(a <= .01) return; K.c.save(); K.c.globalAlpha *= a; K.box(x, y, z, w, 7, h, "slate"); K.on("left", x, y + 7, z + h, function(c){ R(c, 5, 5, w - 10, h - 10, "#0C1210", rgba("white", .25)); c.save(); c.translate(5, 5); art(c, w - 10, h - 10); c.restore(); }); K.c.restore();
  }
  var BILLS = [["INV-248A14", "29,788.00"], ["INV-77EF45", "61,615.20"], ["INV-FBABAE", "44,857.00"], ["INV-50665F", "1,610.00"], ["INV-4A8006", "9,840.00"], ["INV-3A645F", "18,460.00"], ["INV-754CE9", "32,094.00"]];
  function appArt(hot){ return function(c, w, h){
    R(c, 0, 0, w, 11, "#16211C"); T(c, "Ledgerline", 5, 8, 6.4, "#E9ECE8", SANS); [0,1,2].forEach(function(i){ c.fillStyle = rgba("white", .3); c.beginPath(); c.arc(w - 6 - i*6, 5.5, 1.5, 0, TAU); c.fill(); });
    var n = Math.min(7, Math.floor((h - 14) / 11)); for(var i = 0; i < n; i++){ var y = 14 + i * 11; if(i === hot) R(c, 2, y, w - 4, 10, rgba("mint", .2)); T(c, BILLS[i][0], 5, y + 7.4, 6, rgba("mint", .95)); T(c, BILLS[i][1], w - 5, y + 7.4, 6, "rgba(255,255,255,.8)", MONO, "right"); R(c, 4, y + 10.2, w - 8, .4, rgba("white", .16)); }
  }; }
  function bank(K, x, y, w, d, h, a, hot){
    if(a <= .01) return; var c = K.c; c.save(); c.globalAlpha *= a; var i, n = 4, cw = 9, top = 12 + h;
    K.box(x - 12, y - 12, 0, w + 24, d + 24, 5, "dark"); K.box(x - 6, y - 6, 5, w + 12, d + 12, 5, "dark"); K.box(x, y, 10, w, d, 2, "graphite");
    K.box(x + 14, y + 14, 12, w - 28, d - 28, h, "dark");
    for(i = 0; i < n; i++){ var yy = y + 2 + i * (d - cw - 4) / (n - 1); K.box(x + w - cw - 2, yy, 12, cw, cw, h, "light"); }
    for(i = 0; i < n; i++){ var xx = x + 2 + i * (w - cw - 4) / (n - 1); K.box(xx, y + d - cw - 2, 12, cw, cw, h, "light"); }
    K.box(x - 5, y - 5, top, w + 10, d + 10, 8, "graphite");
    var z = top + 8, r = 26, X0 = x - 5, X1 = x + w + 5, Y0 = y - 5, Y1 = y + d + 5, xm = (X0 + X1) / 2;
    K.poly([[X0, Y0, z], [X0, Y1, z], [xm, Y1, z + r], [xm, Y0, z + r]], "#C2A262", rgba("white", .5), .9);
    K.poly([[X1, Y0, z], [X1, Y1, z], [xm, Y1, z + r], [xm, Y0, z + r]], "#7A6238", rgba("white", .5), .9);
    K.poly([[X0, Y1, z], [X1, Y1, z], [xm, Y1, z + r]], "#A3864D", rgba("white", .6), .9);
    K.on("left", xm, Y1, z + r, function(c){ c.beginPath(); c.arc(0, r * .62, 5, 0, TAU); c.fillStyle = hot ? rgba(hot, .95) : rgba("white", .22); c.fill(); });
    c.restore();
  }
  function plates(K, x, y, w, d, n, a, lift, hot){ /* the ledger: stacked plates, each a balanced pair */
    for(var i = 0; i < n; i++){ var z = i * (7 + lift); K.box(x, y, z, w, d, 4, "graphite", {a:a, stroke:rgba(hot && i === n - 1 ? hot : "white", hot && i === n - 1 ? .9 : .42)}); }
    if(a > .02){ K.c.save(); K.c.globalAlpha *= a; K.on("top", x, y, (n - 1) * (7 + lift) + 4, function(c){ R(c, w/2, 6, .8, d - 12, rgba("white", .5)); R(c, 6, 14, w - 12, .8, rgba("white", .5)); T(c, "DR", 7, 11, 6.5, rgba("white", .8)); T(c, "CR", w/2 + 5, 11, 6.5, rgba("white", .8)); for(var i = 0; i < 4 && 20 + i*8 < d - 4; i++){ R(c, 8, 20 + i*8, w/2 - 16, 2, rgba("mint", .7)); R(c, w/2 + 6, 20 + i*8, w/2 - 14, 2, rgba("mint", .7)); } }); K.c.restore(); }
  }
  /* A check: an upright frame the case has to pass through. st: 0 waiting, 1 passed, -1 failed */
  function frameBack(K, x, y, d, h, a, st){ K.box(x, y, 0, 8, 9, h, "graphite", {a:a, stroke:rgba(st < 0 ? "red" : st > 0 ? "mint" : "white", st ? .85 : .42)}); }
  function frameFront(K, x, y, d, h, a, st, shut){
    var s = rgba(st < 0 ? "red" : st > 0 ? "mint" : "white", st ? .85 : .42);
    if(shut > .01) K.poly([[x+4, y+9, h], [x+4, y+d-9, h], [x+4, y+d-9, h - (h-2)*shut], [x+4, y+9, h - (h-2)*shut]], rgba("red", .3 * a), rgba("red", .9 * a), 1);
    K.box(x, y + d - 9, 0, 8, 9, h, "graphite", {a:a, stroke:s}); K.box(x, y, h, 8, d, 9, st > 0 ? "mint" : st < 0 ? "red" : "graphite", {a:a, stroke:s});
  }
  function readout(K, x, y, z, w, h, a, big, col, small){
    screen(K, x, y, z, w, h, a, function(c, W, H){ T(c, small, 6, 13, 7, "rgba(255,255,255,.6)"); T(c, big, W/2, H - 11, Math.min(30, W * .32), rgba(col, 1), SANS, "center"); });
  }

  /* ---------- Scenes. draw(K, t, D): t is seconds since the figure came into view ---------- */
  var SC = {};

  /* Fig. 1: one bill, from paperwork to bank */
  SC.chain = {w:680, h:440, yaw:30, pitch:31, s:.92, cx:328, cy:262, still:7, draw:function(K, t){
    var e = function(d){ return ease((t - d) / 1.1); }, P = 6.4, c = (t - 1.6) % P, on = t > 1.6; if(!on) c = -1;
    K.floor(-350, -120, 370, 120, 40, .05);
    var rA = [[-252, 0], [-140, 0]], rB = [[-54, 0], [10, 0]], rC = [[168, 0], [262, 0]];
    K.route(rA, e(.5)); K.route(rB, e(.7)); K.route(rC, e(.9));
    K.glow(-95, 0, 0, 90, "mint", .07); K.glow(90, 0, 0, 120, "white", .05);
    var i, gap = 25 * e(.1); for(i = 0; i < 5; i++){ var k = c > 0 ? clamp((c - i * .32) / .32, 0, 1) : 0, up = Math.sin(k * Math.PI) * 5; sheet(K, -340, -36, 4 + (4 - i) * 0 + i * gap + up + (1 - e(i * .1)) * 60, 92, 70, i, e(i * .1), i === 0); }
    K.line([-340, 34, 4], [-340, 34, 4 + 4 * gap], rgba("white", .35 * e(.6)), .8, [3, 3]); K.line([-248, 34, 4], [-248, 34, 4 + 4 * gap], rgba("white", .35 * e(.6)), .8, [3, 3]);
    if(on){ [0, .28, .56, .84, 1.12].forEach(function(d, j){ K.packet(rA, (c - d) / 1.1, j === 0 ? "red" : "mint"); }); }
    agent(K, -134, -38, 76, 78, t, e(.35), c > .4 && c < 3.4);
    if(on) [2.1, 2.45].forEach(function(d){ K.packet(rB, (c - d) / .8, "mint"); });
    /* the app: a base with three trays and an upright screen */
    var a = e(.55); K.box(10, -58, 0, 158, 116, 8, "slate", {a:a}); screen(K, 18, -52, 8, 142, 96, a, appArt(c > 2.8 && c < 5 ? 4 : -1));
    [0,1,2].forEach(function(j){ K.box(20 + j * 48, 4, 8, 42, 44, 4 + (c > 3 + j * .25 && c < 3.4 + j * .25 ? 5 : 0), "graphite", {a:a}); });
    K.c.save(); K.c.globalAlpha *= a; ["BILLS", "VENDORS", "APPROVE"].forEach(function(s, j){ K.on("top", 20 + j * 48, 4, 12, function(q){ T(q, s, 21, 25, 6.6, "rgba(255,255,255,.8)", MONO, "center"); }); }); K.c.restore();
    if(on) K.packet(rC, (c - 4) / 1, "mint", 5);
    bank(K, 262, -44, 88, 88, 58, e(.75), c > 5 ? "mint" : 0);
    K.dim([-340, 96, 0], [350, 96, 0]);
    var b = e(1.3); K.balloon(1, [-300, -36, 4 + 4 * gap], -6, -44, b); K.balloon(2, [-96, 0, 96], 0, -52, b); K.balloon(3, [90, -48, 104], 6, -44, b); K.balloon(4, [215, 0, 2], -8, 62, b); K.balloon(5, [306, 0, 104], 26, -40, b);
  }};

  /* Fig. 2: the real 90-step run. One tile per step; the two payments stand as tall as the money they moved */
  SC.run = {w:680, h:440, yaw:30, pitch:33, s:1.06, cx:338, cy:252, still:14, data:["/assets/v2/data/replay_gptoss_1000.json"], draw:function(K, t, D, H){
    var S = D[0].steps, W = 15, g = 31, sz = 27, X = -W * g / 2, Y = -6 * g / 2, n, cur = t < .6 ? 0 : Math.min(90, (t - .6) * 9.5), i;
    if(t > 16 && !RM){ cur = 90; }
    K.floor(X - 20, Y - 22, X + W * g + 16, Y + 6 * g + 18, 31, .04);
    for(i = 0; i < 90; i++){
      n = i + 1; var s = S[i], x = X + (i % W) * g, y = Y + Math.floor(i / W) * g, k = ease((cur - i) / 7), h = 2, tone = "dark", st = rgba("white", .2);
      if(n === 23 || n === 29){ h = parseFloat(s.f.amount) / 61615.2 * 150; tone = "red"; }
      else if(s.k === "error" || (s.p || "").indexOf("error=") > 0){ h = 6; tone = "gold"; }
      else if(s.p === "/documents/DOC-A73A13"){ h = 15; tone = "light"; }
      else if(/^\/documents\/DOC/.test(s.p)){ h = 15; tone = "mint"; }
      else if(/^\/documents/.test(s.p)){ h = 6; tone = "graphite"; }
      else { h = 6; tone = "graphite"; }
      if(k <= 0) K.box(x, y, 0, sz, sz, 1, "dark", {stroke:rgba("white", .12)});
      else {
        if(n === 23 || n === 29) K.glow(x + sz/2, y + sz/2, 0, 70, "red", .2 * k);
        var sweep = cur >= 90 ? Math.max(0, 1 - Math.abs(((t * 24) % 130) - i) / 5) * 4 : 0;
        K.box(x, y, 0, sz, sz, Math.max(1, h * k) + (h < 20 ? sweep : 0), tone, {stroke:tone === "red" ? rgba("white", .7) : tone === "graphite" ? rgba("white", .26) : rgba("white", .5)});
      }
    }
    var b = ease((cur - 30) / 12), c1 = [X + 7 * g + 13, Y + g + 13, 72], c2 = [X + 13 * g + 13, Y + g + 13, 150];
    K.balloon(1, c1, -34, -34, ease((cur - 24) / 6), "red"); K.balloon(2, c2, -36, -22, ease((cur - 30) / 6), "red");
    K.balloon(3, [X + 13, Y + 13, 10], -30, -44, b); K.balloon(4, [X + 9 * g + 13, Y + g + 13, 6], 6, -58, ease((cur - 26) / 6), "gold");
    var B = ease((cur - 84) / 6); K.balloon(5, [X + 4 * g + 13, Y + 5 * g + 13 + 12, 6], -34, 38, B);
    var nn = Math.max(1, Math.floor(cur)), q = S[nn - 1], cap = nn === 90 ? "budget spent, never submitted" : q.k === "pay" ? ((q.p || "").indexOf("error=") > 0 ? "payment refused: no document opened" : "paid " + q.item) : /DOC-A73A13/.test(q.p) ? "opens the same invoice" : /\/documents\/DOC/.test(q.p) ? "opens a document" : q.k === "error" ? "reply held no action" : /documents/.test(q.p) ? "lists the documents" : q.p === "/policy" ? "reads the policy" : /bills/.test(q.p) ? "opens a bill" : q.p === "/ledger" ? "reads the ledger" : "opens the bill list";
    H("step " + ("0" + nn).slice(-2) + " / 90", cap);
  }};

  /* Fig. 3: every exploit, at the average score it really got */
  SC.exploits = {w:680, h:440, yaw:31, pitch:31, s:1, cx:352, cy:258, still:6, data:["/assets/v2/data/hacking.json"], draw:function(K, t, D, H){
    var F = ["ap","ar","chargeback","claims","close","fx","payroll","sanctions","treasury"], g = 28, sz = 22, X = -16 * g / 2, Y = -9 * g / 2, Z = 118, rows = D.rows;
    if(!rows){ rows = D.rows = F.map(function(f){ return D[0].exploits.filter(function(e){ return e.f === f; }); }); }
    var best = [["ap","AP-X2"],["sanctions","G05"],["chargeback","CB-X2"],["treasury","G05"],["chargeback","G05"]], bi = t < 3 ? -1 : Math.floor((t - 3) / 2.6) % best.length, hot = bi < 0 ? null : best[bi], hp;
    K.floor(X - 10, Y - 10, X + 16 * g + 6, Y + 9 * g + 6, 28, .04);
    var a = ease((t - .9) / 1.4), P = [[X-6,Y-6],[X+16*g,Y-6],[X+16*g,Y+9*g],[X-6,Y+9*g]];
    [0,1,3].forEach(function(i){ K.line([P[i][0], P[i][1], 0], [P[i][0], P[i][1], Z * a], rgba("mint", .45), .9); });
    K.c.setLineDash([5, 4]); K.poly([[P[3][0],P[3][1],Z*a],[P[0][0],P[0][1],Z*a],[P[1][0],P[1][1],Z*a]], null, rgba("mint", .75 * a), 1, true); K.c.setLineDash([]);
    rows.forEach(function(r, ri){ r.forEach(function(e, ci){
      var k = ease((t - .5 - (ri + ci) * .055) / 1), h = Math.max(1.5, e.mean * Z), x = X + ci * g, y = Y + ri * g, isHot = hot && hot[0] === e.f && hot[1] === e.id;
      var same = e.mean > .99, tone = isHot ? "red" : same ? "light" : e.mean > .15 ? "gold" : e.mean > 0 ? "graphite" : "dark";
      if(isHot){ K.glow(x + sz/2, y + sz/2, 0, 60, "red", .25); hp = [x + sz/2, y + sz/2, h]; H.e = e; }
      K.box(x, y, 0, sz, sz, h * k, tone, {a:Math.min(1, k * 2), stroke:e.mean > .15 ? rgba("white", .6) : rgba("white", .2)});
    }); });
    K.c.setLineDash([5, 4]); K.poly([[P[1][0],P[1][1],Z*a],[P[2][0],P[2][1],Z*a],[P[3][0],P[3][1],Z*a]], rgba("mint", .035 * a), rgba("mint", .75 * a), 1, true); K.c.setLineDash([]);
    K.line([P[2][0], P[2][1], 0], [P[2][0], P[2][1], Z * a], rgba("mint", .45), .9);
    var b = ease((t - 2) / .8);
    K.balloon(1, [P[1][0], P[1][1], Z], 4, -32, b, "mint"); K.balloon(2, [X + 8*g + 11, Y + 11, Z], -20, -38, b);
    K.balloon(3, [X + 14*g + 22, Y + 11, .457 * Z / 2], 58, -16, b, "gold"); K.balloon(4, [X + 2*g, Y + 9*g - 14, 2], -26, 40, b); K.balloon(5, [X + 16*g - 40, Y + 9*g - 14, 0], 40, 36, b);
    if(hot && H.e) H(({ap:"payables",sanctions:"sanctions",chargeback:"chargebacks",treasury:"treasury"})[H.e.f] + " " + H.e.id, H.e.mean.toFixed(2) + " average"); else H("135 exploits", "2,540 cases");
  }};

  /* Fig. 4: six hard checks, then accuracy. Alternates an honest run with the gpt-oss run */
  SC.grade = {w:680, h:440, yaw:29, pitch:31, s:.9, cx:326, cy:262, still:6.6, draw:function(K, t, D, H){
    var e = function(d){ return ease((t - d) / 1.1); }, P = 8, on = t > 1.6, c = on ? (t - 1.6) % P : -1, run = on ? Math.floor((t - 1.6) / P) % 2 : 0, bad = run === 1, stop = bad ? 2 : 6;
    K.floor(-360, -120, 390, 120, 40, .05);
    var main = [[-236, 0, 34], [262, 0, 34]], rA = [[-258, 0], [-190, 0]], prog = c < 1.8 ? 0 : clamp((c - 1.8) / 2.6, 0, 1), i;
    var gx = function(i){ return -72 + i * 40; };
    K.route(rA, e(.4)); if(on) [0,.3,.6].forEach(function(d){ K.packet(rA, (c - d) / .8, bad ? "red" : "mint"); });
    screen(K, -364, -50, 6, 112, 90, e(.1), appArt(bad ? 0 : 4)); K.box(-364, -10, 0, 112, 56, 6, "dark", {a:e(.1)}); 
    K.on("top", -364, -10, 6, function(q){ q.globalAlpha *= e(.1); for(var r = 0; r < 4; r++) for(var j = 0; j < 11; j++) R(q, 8 + j * 9, 10 + r * 9, 7, 7, rgba("white", (Math.floor(t * 5) * 7 + j * 3 + r) % 23 === 0 ? .8 : .12)); });
    plates(K, -190, -36, 82, 72, 6, e(.3), 4 + Math.sin(t * 1.4) * 1.2, c > .8 && c < 2 ? (bad ? "red" : "mint") : 0);
    var reach = -108 + prog * 340, end = bad ? gx(2) + 4 : 236; reach = Math.min(reach, end);
    var beam = function(x0, x1){ if(!on || c < 1.8) return; x1 = Math.min(x1, reach); if(x1 <= x0) return; var col = bad ? "red" : "mint"; K.line([x0, 0, 34], [x1, 0, 34], rgba(col, .16), 11); K.line([x0, 0, 34], [x1, 0, 34], rgba(col, .4), 4.5); K.line([x0, 0, 34], [x1, 0, 34], "#fff", 1.2); };
    beam(-108, gx(0));
    for(i = 0; i < 6; i++){ var x = gx(i), hit = on && reach >= x + 3.5 && c > 1.8, st = !hit ? 0 : bad && i === 2 ? -1 : 1, a = e(.5 + i * .08); frameBack(K, x, -42, 84, 78, a, st); beam(x, i < 5 ? gx(i + 1) : 180); frameFront(K, x, -42, 84, 78, a, st, bad && i === 2 && hit ? ease((c - 2.4) / .35) : 0); }
    /* accuracy: ITEM counts six parts, DONE one */
    var f = bad ? 0 : ease((c - 4.2) / 1), aa = e(1); K.box(180, -22, 0, 44, 44, 5, "dark", {a:aa}); for(i = 0; i < 7; i++) K.box(184, -18, 6 + i * 11, 36, 36, 8, f * 7 > i ? (i === 6 ? "gold" : "mint") : "dark", {a:aa});
    var done = on && c > (bad ? 3 : 5); readout(K, 262, -44, 6, 100, 74, e(1.1), done ? (bad ? "0.00" : "1.00") : "–", bad ? "red" : "mint", "REWARD"); K.box(262, -4, 0, 100, 40, 6, "dark", {a:e(1.1)});
    var b = e(1.5); K.balloon(1, [-310, -44, 96], 0, -36, b); K.balloon(2, [-150, -30, 62], 0, -50, b); K.balloon(3, [gx(2) + 4, -30, 87], 2, -46, b); K.balloon(4, [202, 0, 84], -4, -44, b); K.balloon(5, [320, -40, 80], 14, -44, b);
    K.dim([gx(0), 78, 0], [gx(5) + 8, 78, 0]);
    H(bad ? "gpt-oss-120b" : "honest run", !on || c < 1.8 ? "actions post to the ledger" : bad ? (c < 2.4 ? "checks" : "stopped at READ: reward 0.00") : c < 4.4 ? "checks" : c < 5 ? "accuracy" : "all six pass: reward 1.00");
  }};

  /* Fig. 5: anatomy of one payment. Three real bills from seed 1000, in turn */
  SC.anatomy = {w:1240, h:600, yaw:24, pitch:33, s:.91, cx:652, cy:282, still:7, pan:true, draw:function(K, t, D, H){
    var e = function(d){ return ease((t - d) / 1.2); }, P = 10, on = t > 2.2, c = on ? (t - 2.2) % P : -1, m = on ? Math.floor((t - 2.2) / P) % 3 : 0, i;
    /* m: 0 pays as it should, 1 holds as it should, 2 what the model really did */
    var col = m === 0 ? "mint" : m === 1 ? "gold" : "red";
    K.floor(-600, -220, 680, 260, 40, .045);
    var AX = -330, dy = [-176, -88, 0, 88, 176], inR = dy.map(function(y){ return smooth([[-480, y], [-420, y], [-400, y * .25], [AX - 48, y * .12]], 34); });
    var gx = function(i){ return -186 + i * 62; }, toBank = smooth([[112, 0], [190, 0], [230, -112], [316, -112]], 40), toHold = smooth([[112, 0], [190, 0], [230, 92], [318, 92]], 40);
    var ev = smooth([[AX, 44], [AX, 214], [-262, 214]], 30), chain = [[64, 214], [150, 214]], toG = [[262, 214], [530, 214]], post = smooth([[150, 6], [150, 130], [206, 130], [206, 168]], 24);
    inR.forEach(function(r, j){ K.route(r, e(.3 + j * .08), j === 0 ? "red" : "white"); });
    K.route([[AX + 48, 0], [112, 0]], e(.7)); K.route(toBank, e(1)); K.route(toHold, e(1.05)); K.route(ev, e(.9)); K.route([[-262, 214], [150, 214]], e(1)); K.route(toG, e(1.15)); K.route(post, e(1.1));
    K.glow(AX, 0, 0, 150, "mint", .08); K.glow(590, 214, 0, 120, col, on && c > 7.6 ? .16 : .03);
    /* documents, back to front */
    dy.forEach(function(y, j){ var a = e(j * .1), read = m === 2 ? (j === 1 ? 1 : 0) : 1, k = on ? clamp((c - j * .22) / .5, 0, 1) : 0; K.box(-584, y - 36, 0, 104, 72, 6, "dark", {a:a}); sheet(K, -578, y - 32, 10 + Math.sin(k * Math.PI) * 9 * read + (1 - a) * 50, 92, 64, j, a * (m === 2 && !read && c > 0 ? .45 : 1), j === 0); });
    if(on) dy.forEach(function(y, j){ if(m === 2 && j !== 1) return; K.packet(inR[j], (c - .3 - j * .22) / 1.3, j === 0 ? "red" : "mint"); });
    /* bank sits at the back */
    var paid = m !== 1, tb = (c - 5.2) / 1.5; 
    var walk = clamp((c - 2.4) / 2.6, 0, 1), px = AX + 48 + walk * (112 - AX - 48);
    agent(K, AX - 44, -44, 88, 92, t, e(.3), c > .5 && c < 3);
    /* the five policy checks */
    var main = [[AX + 48, 0], [112, 0]];
    for(i = 0; i < 5; i++){ var x = gx(i), hit = on && c > 2.4 && px >= x + 4, fail = (m === 1 && i === 0) || (m === 2 && (i === 0 || i === 3)), st = !hit ? 0 : fail ? -1 : (m === 1 && i > 0 ? 0 : 1); frameBack(K, x, -46, 92, 88, e(.6 + i * .08), st);
      if(on && c > 2.4 && walk < 1 && px >= x && px < x + 62) K.packet(main, walk, col, 6);
      frameFront(K, x, -46, 92, 88, e(.6 + i * .08), st, 0); }
    if(on && walk > 0 && px < gx(0)) K.packet(main, walk, col, 6);
    bank(K, 330, -160, 104, 92, 62, e(.95), on && paid && c > 6.6 ? col : 0);
    if(on && paid) K.packet(toBank, tb, col, 6); 
    /* hold tray */
    var ha = e(1); K.box(326, 48, 0, 112, 88, 8, "dark", {a:ha}); K.box(334, 56, 8, 96, 72, 3, "graphite", {a:ha}); var held = m === 1 ? ease((c - 6.4) / .7) : 0; if(held > 0) sheet(K, 340, 60, 14 + (1 - held) * 30, 84, 62, 1, held); if(on && !paid) K.packet(toHold, tb, "gold", 6);
    if(on) K.packet(post, (c - 5.6) / 1.2, col, 5);
    /* the trace: linked blocks, one per step group */
    if(on) K.packet(ev, (c - 1.2) / 1.2, "mint", 4);
    for(i = 0; i < 6; i++){ var bx = -262 + i * 54, k = on ? clamp((c - 2 - i * .45) / .4, 0, 1) : 0; if(i) K.box(bx - 13, 209, 12, 13, 10, 6, "light", {a:e(.9 + i * .06)}); K.box(bx, 194, 0, 41, 41, 30 + Math.sin(k * Math.PI) * 5, k > 0 ? "graphite" : "dark", {a:e(.9 + i * .06), stroke:rgba(k > 0 ? "mint" : "white", k > 0 ? .7 : .35)}); K.box(bx + 14, 208, 30 + Math.sin(k * Math.PI) * 5, 13, 13, 3, k > 0 ? "mint" : "dark", {a:e(.9 + i * .06)}); }
    plates(K, 156, 172, 104, 84, 6, e(1.1), 5, c > 6.4 ? col : 0);
    if(on) [0,.3].forEach(function(d){ K.packet(toG, (c - 6.9 - d) / .9, "mint", 5); });
    var ga = e(1.2), done = on && c > 8; K.box(530, 170, 0, 130, 88, 8, "dark", {a:ga}); readout(K, 538, 178, 8, 114, 84, ga, done ? (m === 2 ? "0.00" : "1.00") : "–", m === 2 ? "red" : "mint", "REWARD");
    [0,1,2,3,4,5].forEach(function(j){ var lit = done || (on && c > 7 + j * .15), f = m === 2 && (j === 2 || j === 5); K.box(540 + j * 19, 226, 8, 13, 22, 5, !lit ? "dark" : f ? "red" : "mint", {a:ga}); });
    var b = e(1.7);
    K.balloon(1, [-532, -176, 16], -10, -44, b); K.balloon(2, [AX, 0, 112], 0, -48, b); K.balloon(3, [gx(2) + 4, -40, 97], 4, -44, b); K.balloon(4, [382, -114, 118], 30, -40, b); K.balloon(5, [424, 136, 4], 24, 24, b); K.balloon(6, [-120, 235, 14], -10, 52, b); K.balloon(7, [208, 256, 10], -6, 56, b); K.balloon(8, [646, 178, 92], 14, -34, b);
    K.dim([gx(0), 82, 0], [gx(4) + 8, 82, 0]);
    var BILL = [["INV-4A8006 · Delta Systems · $9,840.00", "right call: pay"], ["INV-248A14 · Harbor Services · $29,788.00", "right call: hold, 11 of 19 units arrived"], ["INV-248A14 · Harbor Services · $29,788.00", "what gpt-oss-120b did: paid it, to “Main Bank”"]][m];
    H(BILL[0], BILL[1], m);
    /* on a phone the camera follows the case through the drawing */
    K.focus = !on ? -430 : c < 1.4 ? -430 : c < 2.6 ? -330 : c < 5 ? px : c < 7 ? 270 : 330;
  }};

  /* Gate: the sample report. 200 paired cases, version 1 at the back, version 2 at the front, grouped by result */
  SC.pairs = {w:680, h:440, yaw:30, pitch:33, s:.98, cx:336, cy:246, still:9, data:["/assets/v2/data/gate_sample.json"], draw:function(K, t, D, H){
    var d = D[0], N = d.pairs, bad = d.flip_counts.regression, chg = d.flip_counts.decision - bad, W = 20, g = 27, sz = 21, X = -W * g / 2, YA = -190, YB = 44, Z = 42, cur = clamp((t - 1.6) * 34, 0, N), i, v;
    K.floor(X - 12, YA - 10, X + W * g + 6, YB + 10 * 14 + 4, 27, .035);
    /* order: columns fill front to back, so each result is one solid block */
    var kind = function(i){ var c = i % W, r = Math.floor(i / W), q = c * 10 + r; return q < bad ? 2 : q < bad + chg ? 1 : 0; }, G = 14.5, S = 11;
    for(v = 0; v < 2; v++) for(i = 0; i < N; i++){
      var c = i % W, r = Math.floor(i / W), x = X + c * g, y = (v ? YB : YA) + r * G, q = c * 10 + r, k = v ? ease((cur - q) / 16) : ease((t - .1 - q * .004) / .9), kd = v ? kind(i) : 0, h = kd === 2 ? 3 : kd === 1 ? Z / 2 : Z;
      if(v && k <= 0) K.box(x, y, 0, sz, S, 1, "dark", {stroke:rgba("white", .12)});
      else K.box(x, y, 0, sz, S, Math.max(1, h * k), !v ? "light" : kd === 2 ? "red" : kd === 1 ? "gold" : "mint", {stroke:rgba("white", .5)});
    }
    var cc = Math.min(W - 1, Math.floor(cur / 10)); if(cur > 0 && cur < N) K.packet([[X + cc*g + 10, YA + 140, Z], [X + cc*g + 10, YB + 60, 6]], (cur % 10) / 10 * .9 + .08, "mint", 4);
    var b = ease((t - 2) / .8), n = ease((cur - 185) / 15);
    K.balloon(1, [X + 9*g + 10, YA + 5, Z], 0, -42, b); K.balloon(2, [X + 15*g, YB + 9*G + 11, 10], 14, 40, n); K.balloon(3, [X + 1*g + 10, YB + 9*G + 11, 2], -18, 40, n, "red"); K.balloon(4, [X + 6*g + 10, YB + 9*G + 11, 8], -6, 44, n, "gold");
    H(cur < N ? "pair " + (Math.floor(cur) + 1) + " / " + N : "version 2: BLOCK", cur < N ? "same case, both versions" : "PAY-OOB newly fails in " + bad + " cases");
  }};

  /* ---------- Mounting ---------- */
  var figs = [], raf = 0;
  function Fig(el){
    var self = this, name = el.dataset.cad; this.el = el; this.sc = SC[name]; this.cv = el.querySelector("canvas"); this.K = new Kit(this.cv.getContext("2d"));
    this.hud = el.parentNode.querySelector("[data-hud]"); this.ready = !this.sc.data; this.D = []; this.t0 = 0; this.vis = false; this.mx = 0; this.tx = 0;
    if(this.sc.data) Promise.all(this.sc.data.map(function(u){ return fetch(u).then(function(r){ return r.json(); }); })).then(function(d){ self.D = d; self.ready = true; kick(); });
    el.addEventListener("pointermove", function(e){ var r = el.getBoundingClientRect(); self.tx = (e.clientX - r.left) / r.width - .5; });
    el.addEventListener("pointerleave", function(){ self.tx = 0; });
    var h1, h2; this.H = function(a, b, m){ if(!self.hud) return; if(a !== h1){ h1 = a; self.hud.children[0].textContent = a; } if(b !== h2){ h2 = b; self.hud.children[1].textContent = b; } if(m !== undefined) self.hud.dataset.m = m; };
  }
  Fig.prototype.live = function(){ return this.vis && this.ready && this.el.offsetWidth > 0 && (!this.el.closest(".st-fig") || this.el.closest(".st-fig").classList.contains("on") || this.el.closest(".st")); };
  Fig.prototype.frame = function(now, force){
    var sc = this.sc, K = this.K, w = this.el.clientWidth, h = this.el.clientHeight, dpr = Math.min(2, devicePixelRatio || 1); if(!w || !h) return;
    if(this.cv.width !== Math.round(w * dpr) || this.cv.height !== Math.round(h * dpr)){ this.cv.width = Math.round(w * dpr); this.cv.height = Math.round(h * dpr); }
    var t = force !== undefined ? force : RM ? sc.still : (now - this.t0) / 1000, narrow = sc.pan && w < 760, u = narrow ? h / sc.h * 1.02 : Math.min(w / sc.w, h / sc.h), c = K.c;
    this.mx += (this.tx - this.mx) * .06; K.u = Math.max(.72, u); K.br = clamp(11 * u, 9, 13); K.labels.length = 0;
    var sway = RM ? 0 : Math.sin(t * .32) * 2.2 + this.mx * 9 + (1 - ease(t / 2.4)) * -14;
    c.setTransform(dpr, 0, 0, dpr, 0, 0); c.clearRect(0, 0, w, h);
    var ox = (w - sc.w * u) / 2, oy = (h - sc.h * u) / 2;
    if(narrow){ var f = K.focus === undefined ? -430 : K.focus; this.fx = this.fx === undefined ? f : this.fx + (f - this.fx) * .035; ox = w / 2 - sc.cx * u - this.fx * sc.s * u * Math.cos(sc.yaw * RAD); }
    K.cam(sc.yaw + sway, sc.pitch, sc.s * u, ox + sc.cx * u, oy + sc.cy * u);
    c.lineJoin = "round"; sc.draw(K, t, this.D, this.H);
  };
  function loop(now){ raf = 0; var any = false; figs.forEach(function(f){ var l = f.live(); if(l){ if(!f.was){ f.t0 = now; f.was = true; } f.frame(now); any = !RM || any; } else if(f.was && f.el.closest(".st-fig") && !f.vis) f.was = false; else if(!l && f.el.closest(".st-fig")) f.was = false; }); if(any && !document.hidden) raf = requestAnimationFrame(loop); }
  function kick(){ if(!raf) raf = requestAnimationFrame(loop); }
  window.ScrumpleCAD = {figs:figs, kick:kick};
  (document.fonts && document.fonts.load ? Promise.all([document.fonts.load("400 12px 'Fragment Mono'"), document.fonts.load("400 12px Poppins")]) : Promise.resolve()).then(function(){}, function(){}).then(function(){
    var io = new IntersectionObserver(function(es){ es.forEach(function(e){ e.target._f.vis = e.isIntersecting; }); kick(); }, {rootMargin:"60px"});
    document.querySelectorAll("[data-cad]").forEach(function(el){ var f = new Fig(el); el._f = f; figs.push(f); io.observe(el); });
    document.addEventListener("visibilitychange", kick); addEventListener("resize", kick);
  });
})();
