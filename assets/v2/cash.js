/* The opening: two spirals of banknotes, one on each side of the player. On "Explore more" they unwind and leave before the windows arrive. */
(function(){
  "use strict";
  var cv = [].slice.call(document.querySelectorAll("[data-cash]")); if(!cv.length) return;
  var RM = matchMedia("(prefers-reduced-motion: reduce)").matches, px = document.querySelector("[data-portal]"), TAU = Math.PI * 2;
  var TW = 300, TH = 132, tex = [];
  function note(paper, ink, back){
    var c = document.createElement("canvas"), i, k; c.width = TW * 2; c.height = TH * 2; var g = c.getContext("2d"); g.scale(2, 2);
    g.fillStyle = paper; g.fillRect(0, 0, TW, TH); g.strokeStyle = ink; g.fillStyle = ink;
    g.lineWidth = 1.4; g.strokeRect(5, 5, TW - 10, TH - 10); g.lineWidth = .5; g.strokeRect(9, 9, TW - 18, TH - 18);
    function ros(x, y, R, r, n, a){ g.globalAlpha = a; g.lineWidth = .5; for(k = 0; k < 5; k++){ g.beginPath(); for(i = 0; i <= 240; i++){ var t = i / 240 * TAU, q = R - k * R * .1 + Math.sin(t * n + k * .55) * r; g[i ? "lineTo" : "moveTo"](x + Math.cos(t) * q, y + Math.sin(t) * q); } g.stroke(); } g.globalAlpha = 1; }
    g.globalAlpha = .35; g.lineWidth = .45; for(k = 0; k < 9; k++){ g.beginPath(); for(i = 0; i <= 120; i++){ var x = 14 + i / 120 * (TW - 28), y = TH / 2 + Math.sin(i / 120 * TAU * 3 + k * .35) * (34 - k * 3); g[i ? "lineTo" : "moveTo"](x, y); } g.stroke(); } g.globalAlpha = 1;
    g.fillStyle = paper; g.beginPath(); g.arc(TW / 2, TH / 2, 42, 0, TAU); g.fill(); ros(TW / 2, TH / 2, 40, 3.4, 18, .85);
    g.fillStyle = paper; g.beginPath(); g.arc(TW / 2, TH / 2, 21, 0, TAU); g.fill(); g.lineWidth = .9; g.stroke();
    /* the Scrumple beam scale */
    g.fillStyle = ink; g.save(); g.translate(TW / 2, TH / 2); if(!back){ g.beginPath(); g.moveTo(0, -1); g.lineTo(7, 11); g.lineTo(-7, 11); g.fill(); g.rotate(-.16); g.fillRect(-14, -3.4, 28, 2.6); g.fillRect(-12.5, -11, 7, 7); } else { g.font = "500 17px Poppins,sans-serif"; g.textAlign = "center"; g.textBaseline = "middle"; g.fillText("100", 0, 1); } g.restore();
    g.font = "500 21px Poppins,sans-serif"; g.textBaseline = "middle"; g.textAlign = "left"; g.fillText("100", 17, 26); g.textAlign = "right"; g.fillText("100", TW - 17, TH - 25);
    ros(TW - 38, 30, 12, 1.6, 12, .8); ros(38, TH - 30, 12, 1.6, 12, .8);
    g.font = "400 6.4px 'Fragment Mono',monospace"; g.textAlign = "right"; g.fillText("REHEARSAL NOTE", TW - 60, 18); g.textAlign = "left"; g.fillText("NOT REAL MONEY", 60, TH - 17);
    return c;
  }
  var S = 15, STEP = 66 * Math.PI / 180, ARC = 61 * Math.PI / 180, start = 0, openAt = 0, raf = 0, last = 0, trav = 0;
  function draw(c, side, t, k){
    var w = c.clientWidth, h = c.clientHeight, d = Math.min(2, devicePixelRatio || 1); if(w < 90 || !h) return;
    if(c.width !== Math.round(w * d)){ c.width = Math.round(w * d); } if(c.height !== Math.round(h * d)) c.height = Math.round(h * d);
    var g = c.getContext("2d"), R = Math.min(128, w * .4), nh = R * ARC * TH / TW * 1.0, pitch = nh * 2.05, n = Math.ceil((h / pitch + 2.4) * TAU / STEP), el = .3, i, j, quads = [];
    g.setTransform(d, 0, 0, d, 0, 0); g.clearRect(0, 0, w, h);
    var grow = 1 + k * 1.7, off = trav % STEP, idx = Math.floor(trav / STEP), lean = side * .1;
    function P(a, v, rr){ var y = h + pitch * 1.1 - a / TAU * pitch * (1 + k * .5) + v, X = Math.cos(a * side) * rr, Z = Math.sin(a * side) * rr, sy = y - h / 2 + Z * Math.sin(el); return [w / 2 + X - sy * lean * .6 - side * k * w * .5, h / 2 + sy, Z]; }
    for(i = 0; i < n; i++){ var born = RM ? 1 : Math.min(1, Math.max(0, (t * 1.5 - i * .055))); born = 1 - Math.pow(1 - born, 3); if(born <= 0) continue;
      for(j = 0; j < S; j++){ var a0 = i * STEP + off + j / S * ARC, a1 = a0 + ARC / S, rr = R * grow * (1.35 - .35 * born), f = 1 + .035 * Math.sin((j / S) * Math.PI * 2 + t * 1.3 + i);
        var p = P(a0, -nh / 2, rr * f), q = P(a1, -nh / 2, rr * f), s = P(a0, nh / 2, rr * f); quads.push({z:(p[2] + q[2]) / 2 / R, p:p, q:q, s:s, j:j, i:i - idx, b:born}); } }
    quads.sort(function(a, b){ return a.z - b.z; });
    quads.forEach(function(u){
      var out = u.z > 0, T = tex[(((u.i % 4) + 4) % 4) * 2 + (out ? 0 : 1)], flip = (u.q[0] < u.p[0]), jj = flip ? S - 1 - u.j : u.j, A = flip ? u.q : u.p, B = flip ? u.p : u.q, dy = flip ? u.q[1] - u.p[1] : 0;
      g.save(); g.globalAlpha = u.b * (1 - k) * (out ? 1 : .8);
      g.beginPath(); g.moveTo(u.p[0], u.p[1]); g.lineTo(u.q[0], u.q[1]); g.lineTo(u.q[0], u.q[1] + u.s[1] - u.p[1]); g.lineTo(u.s[0], u.s[1]); g.closePath();
      var sw = TW * 2 / S;
      g.save(); g.transform((B[0] - A[0]) / sw, (B[1] - A[1]) / sw, 0, (u.s[1] - u.p[1]) / (TH * 2), A[0], A[1]); g.drawImage(T, jj * sw, 0, sw, TH * 2, -1.5, 0, sw + 3, TH * 2); g.restore();
      var sh = out ? (1 - u.z) * .3 : .34 - u.z * .16; g.fillStyle = "rgba(11,31,24," + Math.max(0, sh).toFixed(3) + ")"; g.fill(); g.restore();
    });
  }
  function loop(now){ raf = 0; if(!start){ start = now; last = now; } var dt = Math.min(.05, (now - last) / 1000); last = now;
    var k = 0; if(px.classList.contains("open")){ if(!openAt) openAt = now; k = RM ? 1 : Math.min(1, (now - openAt) / 620); k = k * k * (3 - 2 * k); }
    trav += dt * (RM ? 0 : .26 + k * 5); var t = RM ? 9 : (now - start) / 1000;
    cv.forEach(function(c){ draw(c, c.dataset.cash === "l" ? 1 : -1, t, k); });
    if(k >= 1){ cv.forEach(function(c){ c.style.display = "none"; }); return; }
    if(!RM && vis && !document.hidden) raf = requestAnimationFrame(loop); }
  function kick(){ if(!raf) raf = requestAnimationFrame(loop); }
  var vis = true; window.ScrumpleCash = {kick:kick};
  var f = document.fonts && document.fonts.load ? Promise.all([document.fonts.load("500 20px Poppins"), document.fonts.load("400 7px 'Fragment Mono'")]) : Promise.resolve();
  f.then(null, function(){}).then(function(){
    [["#EEF5F0", "#12352A"], ["#DCEBE2", "#12352A"], ["#F7F2E4", "#7A5A1E"], ["#E6F1EA", "#1F5A43"]].forEach(function(p){ tex.push(note(p[0], p[1], false), note(p[0], p[1], true)); });
    new IntersectionObserver(function(e){ vis = e[0].isIntersecting; if(vis){ last = performance.now(); kick(); } }).observe(px); addEventListener("resize", kick); document.addEventListener("visibilitychange", kick); kick();
  });
})();
