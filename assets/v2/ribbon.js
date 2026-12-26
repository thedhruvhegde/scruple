/* The opening: two spirals of banknotes, one on each side of the film. They turn slowly, and faster while the page scrolls.
   The notes are drawings: each says "Rehearsal note, not real money". */
(function(){
  "use strict";
  var S = window.Scrumple, box = document.querySelector("[data-open]"), cv = [].slice.call(document.querySelectorAll("[data-ribbon]")); if(!box || !cv.length) return;
  var TAU = Math.PI * 2, TW = 300, TH = 132, LEVELS = 10, tex = [];
  function note(paper, ink, back){
    var c = document.createElement("canvas"), i, k; c.width = TW * 1.5; c.height = TH * 1.5; var g = c.getContext("2d"); g.scale(1.5, 1.5);
    g.fillStyle = paper; g.fillRect(0, 0, TW, TH); g.strokeStyle = ink; g.fillStyle = ink;
    g.lineWidth = 1.6; g.strokeRect(5, 5, TW - 10, TH - 10); g.lineWidth = .6; g.strokeRect(9, 9, TW - 18, TH - 18);
    function ros(x, y, R, r, n, a){ g.globalAlpha = a; g.lineWidth = .6; for(k = 0; k < 5; k++){ g.beginPath(); for(i = 0; i <= 240; i++){ var t = i / 240 * TAU, q = R - k * R * .1 + Math.sin(t * n + k * .55) * r; g[i ? "lineTo" : "moveTo"](x + Math.cos(t) * q, y + Math.sin(t) * q); } g.stroke(); } g.globalAlpha = 1; }
    g.globalAlpha = .35; g.lineWidth = .5; for(k = 0; k < 9; k++){ g.beginPath(); for(i = 0; i <= 120; i++){ var x = 14 + i / 120 * (TW - 28), y = TH / 2 + Math.sin(i / 120 * TAU * 3 + k * .35) * (34 - k * 3); g[i ? "lineTo" : "moveTo"](x, y); } g.stroke(); } g.globalAlpha = 1;
    g.fillStyle = paper; g.beginPath(); g.arc(TW / 2, TH / 2, 42, 0, TAU); g.fill(); ros(TW / 2, TH / 2, 40, 3.4, 18, .85);
    g.fillStyle = paper; g.beginPath(); g.arc(TW / 2, TH / 2, 21, 0, TAU); g.fill(); g.lineWidth = 1; g.stroke();
    g.fillStyle = ink; g.save(); g.translate(TW / 2, TH / 2);
    if(!back){ g.beginPath(); g.moveTo(0, -1); g.lineTo(7, 11); g.lineTo(-7, 11); g.fill(); g.rotate(-.16); g.fillRect(-14, -3.4, 28, 2.6); g.fillRect(-12.5, -11, 7, 7); }
    else { g.font = "600 17px Poppins,sans-serif"; g.textAlign = "center"; g.textBaseline = "middle"; g.fillText("100", 0, 1); }
    g.restore();
    g.font = "600 21px Poppins,sans-serif"; g.textBaseline = "middle"; g.textAlign = "left"; g.fillText("100", 17, 26); g.textAlign = "right"; g.fillText("100", TW - 17, TH - 25);
    ros(TW - 38, 30, 12, 1.6, 12, .8); ros(38, TH - 30, 12, 1.6, 12, .8);
    g.font = "400 7px Poppins,sans-serif"; g.textAlign = "right"; g.fillText("REHEARSAL NOTE", TW - 60, 18); g.textAlign = "left"; g.fillText("NOT REAL MONEY", 60, TH - 17);
    return c;
  }
  /* every note is stored at ten depths of shade, so slices can overlap without a visible seam */
  function shades(src, back){ var out = [], i; for(i = 0; i < LEVELS; i++){ var c = document.createElement("canvas"), g; c.width = src.width; c.height = src.height; g = c.getContext("2d"); g.drawImage(src, 0, 0); g.fillStyle = "rgba(12,48,36," + (back ? .2 + .3 * i / (LEVELS - 1) : .34 * i / (LEVELS - 1)) + ")"; g.fillRect(0, 0, c.width, c.height); out.push(c); } return out; }

  var N = 20, STEP = 66 * Math.PI / 180, ARC = 61 * Math.PI / 180, TILT = Math.sin(.3), turn = 0, speed = 2.2, last = 0, raf = 0, seen = true, lastY = scrollY, time = 0;
  function draw(c){
    var w = c.clientWidth, h = c.clientHeight, d = Math.min(1.5, devicePixelRatio || 1); if(w < 90 || !h) return;
    var W = Math.round(w * d), H = Math.round(h * d); if(c.width !== W || c.height !== H){ c.width = W; c.height = H; }
    var side = c.dataset.ribbon === "l" ? 1 : -1, g = c.getContext("2d"), R = Math.min(128, w * .42), nh = R * ARC * TH / TW, pitch = nh * 2.05, n = Math.ceil((h / pitch + 2.4) * TAU / STEP);
    var off = turn % STEP, idx = Math.floor(turn / STEP), q = [], i, j;
    g.setTransform(d, 0, 0, d, 0, 0); g.clearRect(0, 0, w, h);
    function P(a, r){ var z = Math.sin(a * side), sy = h / 2 + pitch * 1.1 - a / TAU * pitch - nh / 2 + z * r * TILT; return [w / 2 + Math.cos(a * side) * r - sy * side * .05, h / 2 + sy, z]; }
    for(i = 0; i < n; i++) for(j = 0; j < N; j++){
      var a = i * STEP + off + j / N * ARC, r = R * (1 + .03 * Math.sin(j / N * TAU + time * 1.1 + i - idx)), p = P(a, r), o = P(a + ARC / N, r);
      if(p[1] > h + 4 || p[1] < -nh - 40) continue;
      q.push([(p[2] + o[2]) / 2, p, o, j, (((i - idx) % 4) + 4) % 4]);
    }
    q.sort(function(x, y){ return x[0] - y[0]; });
    var sw = TW * 1.5 / N, sh = TH * 1.5;
    q.forEach(function(u){
      var z = u[0], front = z > 0, flip = u[2][0] < u[1][0], A = flip ? u[2] : u[1], B = flip ? u[1] : u[2], k = flip ? N - 1 - u[3] : u[3];
      var T = tex[u[4]][front ? 0 : 1][Math.min(LEVELS - 1, Math.floor((front ? 1 - z : -z) * LEVELS))], x = Math.max(0, k * sw - 1), x2 = Math.min(TW * 1.5, (k + 1) * sw + 1);
      g.setTransform(d * (B[0] - A[0]) / sw, d * (B[1] - A[1]) / sw, 0, d * nh / sh, d * A[0], d * A[1]);
      g.drawImage(T, x, 0, x2 - x, sh, x - k * sw, 0, x2 - x, sh);
    });
  }
  function still(){ return S.rm.matches || box.classList.contains("paused"); }
  function frame(now){
    raf = 0; if(last && now - last < 28 && scrollY === lastY){ raf = requestAnimationFrame(frame); return; } var dt = last ? Math.min(.05, (now - last) / 1000) : 0; last = now;
    var dy = scrollY - lastY; lastY = scrollY;
    if(!still()){ speed += (.24 + Math.min(4, Math.abs(dy) * .09) - speed) * Math.min(1, dt * 3.5); turn += dt * speed * (dy < 0 ? -1 : 1); time += dt; }
    cv.forEach(draw);
    if(!still() && seen && !document.hidden) raf = requestAnimationFrame(frame);
  }
  function kick(){ if(!raf){ last = 0; raf = requestAnimationFrame(frame); } }
  (document.fonts && document.fonts.load ? document.fonts.load("600 20px Poppins") : Promise.resolve()).catch(function(){}).then(function(){
    [["#EEF5F0", "#12352A"], ["#DCEBE2", "#12352A"], ["#F7F2E4", "#7A5A1E"], ["#E6F1EA", "#1F5A43"]].forEach(function(p){ tex.push([shades(note(p[0], p[1], false), false), shades(note(p[0], p[1], true), true)]); });
    turn = 400; new IntersectionObserver(function(e){ seen = e[0].isIntersecting; if(seen) kick(); }).observe(box);
    addEventListener("resize", kick); document.addEventListener("visibilitychange", kick); box.addEventListener("motion", kick); kick(); box.classList.add("ready");
  });
})();
