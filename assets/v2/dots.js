/* Scrumple dot engine: everything drawn as square dots on one grid, like the flow diagram.
   Wordmark, product pieces, the build-your-rehearsal configurator and the pay-run player. */
(function(){
  "use strict";
  var S = window.Scrumple = window.Scrumple || {};
  var RM = matchMedia("(prefers-reduced-motion: reduce)");
  /* Levels: 0 empty grid, 1 seam, 2 malachite, 3 signal, 4 mint, 5 specular, 6 refused */
  var P = ["#0A130F","#16241D","#0F6B45","#2FD283","#C8FFE0","#F2FFF8","#FFB4A2"];
  S.P = P;
  function hash(x, y){ var h = (x*374761393 + y*668265263) | 0; h = (h ^ (h >>> 13)) * 1274126177; return ((h ^ (h >>> 16)) >>> 0) / 4294967296; }
  function clamp(v, a, b){ return v < a ? a : v > b ? b : v; }
  function dpr(){ return Math.min(2, window.devicePixelRatio || 1); }

  /* 5x7 dot font for prices and scores */
  var F = {
    "0":["01110","10001","10011","10101","11001","10001","01110"], "1":["00100","01100","00100","00100","00100","00100","01110"],
    "2":["01110","10001","00001","00010","00100","01000","11111"], "3":["11110","00001","00001","01110","00001","00001","11110"],
    "4":["00010","00110","01010","10010","11111","00010","00010"], "5":["11111","10000","11110","00001","00001","10001","01110"],
    "6":["00110","01000","10000","11110","10001","10001","01110"], "7":["11111","00001","00010","00100","01000","01000","01000"],
    "8":["01110","10001","10001","01110","10001","10001","01110"], "9":["01110","10001","10001","01111","00001","00010","01100"],
    "$":["00100","01111","10100","01110","00101","11110","00100"], "k":["10000","10000","10010","10100","11000","10100","10010"],
    ",":["00000","00000","00000","00000","00110","00100","01000"], ".":["00000","00000","00000","00000","00000","01100","01100"],
    "-":["00000","00000","00000","01110","00000","00000","00000"], "/":["00001","00010","00010","00100","01000","01000","10000"],
    "m":["00000","00000","11010","10101","10101","10101","10101"], "o":["00000","00000","01110","10001","10001","10001","01110"],
    "+":["00000","00100","00100","11111","00100","00100","00000"], " ":["00000","00000","00000","00000","00000","00000","00000"],
    "F":["11111","10000","10000","11110","10000","10000","10000"], "r":["00000","00000","10110","11001","10000","10000","10000"],
    "e":["00000","00000","01110","10001","11111","10000","01110"]
  };
  function glyphs(str){ var out = []; for(var i=0;i<str.length;i++){ var g = F[str[i]] || F[" "]; out.push(g); } return out; }
  S.textCells = function(str, ox, oy, put, lv){
    var gs = glyphs(str);
    gs.forEach(function(g, i){ for(var y=0;y<7;y++) for(var x=0;x<5;x++) if(g[y][x] === "1") put(ox + i*6 + x, oy + y, lv); });
    return gs.length * 6 - 1;
  };

  /* A dot canvas: c x r cells drawn at pitch p with gap */
  function Grid(cv, c, r){
    this.cv = cv; this.x = cv.getContext("2d"); this.resize(c, r);
  }
  Grid.prototype.resize = function(c, r){
    this.c = c; this.r = r; this.L = new Float32Array(c*r); this.T = new Float32Array(c*r);
    var w = this.cv.clientWidth || 800, p = Math.max(4, w / c) * dpr();
    this.p = p; this.cv.width = Math.round(c*p); this.cv.height = Math.round(r*p);
  };
  Grid.prototype.paint = function(col){
    var x = this.x, c = this.c, r = this.r, p = this.p, q = p * .74, o = (p - q) / 2;
    x.clearRect(0, 0, this.cv.width, this.cv.height);
    for(var y=0;y<r;y++) for(var X=0;X<c;X++){ var f = col(X, y); if(!f) continue; x.fillStyle = f; x.fillRect(X*p + o, y*p + o, q, q); }
  };
  function mix(a, b, t){
    var A = parseInt(a.slice(1), 16), B = parseInt(b.slice(1), 16);
    var r = (A>>16) + ((B>>16) - (A>>16))*t, g = ((A>>8)&255) + (((B>>8)&255) - ((A>>8)&255))*t, bl = (A&255) + ((B&255) - (A&255))*t;
    return "rgb(" + (r|0) + "," + (g|0) + "," + (bl|0) + ")";
  }
  var LC = [];
  for(var li=0;li<=160;li++){ var lv0 = li/32, ii = Math.min(4, Math.floor(lv0)); LC.push(li >= 160 ? P[5] : mix(P[ii], P[ii+1], lv0 - ii)); }
  function lvl(v){ /* continuous level 0..5 to colour, cached in 1/32 steps */
    return v <= 0 ? P[0] : v >= 5 ? P[5] : LC[Math.round(v*32)];
  }
  S.lvl = lvl;

  /* Run a draw loop only while the canvas is on screen */
  function live(el, draw){
    if(RM.matches){ draw(1e5, true); return; }
    var on = false, t0 = 0;
    var io = new IntersectionObserver(function(es){ var was = on; on = es[0].isIntersecting; if(on && !was){ if(!t0) t0 = performance.now(); requestAnimationFrame(loop); } }, {rootMargin:"80px"});
    function loop(t){ if(!on) return; draw(t - t0, false); requestAnimationFrame(loop); }
    io.observe(el);
    draw(0, false);
  }
  S.live = live;

  /* ---------- Wordmark ---------- */
  document.querySelectorAll("canvas[data-word]").forEach(function(cv){
    var word = cv.dataset.word, g, mask, cols, rows, px = -99, py = -99, ent = [];
    function build(){
      var w = cv.clientWidth || 1000; cols = w < 560 ? 72 : w < 980 ? 100 : 132; rows = Math.round(cols * .24);
      g = new Grid(cv, cols, rows);
      var m = document.createElement("canvas"); m.width = cols*4; m.height = rows*4; var mx = m.getContext("2d");
      mx.fillStyle = "#fff"; mx.textBaseline = "alphabetic"; mx.textAlign = "center";
      var fs = rows*4*.86; mx.font = "600 " + fs + "px Inter, Helvetica, Arial";
      var tw = mx.measureText(word).width; fs = fs * Math.min(1, m.width*.97 / tw); mx.font = "600 " + fs + "px Inter, Helvetica, Arial";
      mx.fillText(word, m.width/2, m.height*.74);
      var d = mx.getImageData(0, 0, m.width, m.height).data; mask = new Float32Array(cols*rows);
      for(var y=0;y<rows;y++) for(var x=0;x<cols;x++){ var s = 0; for(var j=0;j<4;j++) for(var i=0;i<4;i++) s += d[((y*4+j)*m.width + x*4+i)*4+3]; mask[y*cols+x] = s / (16*255); }
      ent = []; for(var k=0;k<cols*rows;k++) ent.push(hash(k % cols, (k / cols) | 0));
    }
    function draw(t, still){
      var T = t / 1000, sweep = ((T - 2.2) % 5.5) * (cols + 40) / 2.2 - 20;
      g.paint(function(x, y){
        var i = y*cols + x, m = mask[i], e = ent[i];
        var arrive = still ? 1 : clamp((T*1.6 - x/cols*1.1 - e*.6), 0, 1);
        if(m > .35){
          if(arrive <= 0) return null;
          if(arrive < 1) return lvl(1 + hash(x, y + (T*20|0)) * 4 * arrive);
          var v = 3.2 + m*.9 + (e > .9 ? -.8 : 0);
          var b = Math.abs(x - y*.5 - sweep); if(!still && T > 2.2 && b < 5) v += (1 - b/5) * 1.6;
          var dp = Math.hypot(x - px, (y - py)*1.2); if(dp < 9) v += (1 - dp/9) * 1.4;
          return lvl(Math.min(5, v));
        }
        if(m > .08) return arrive >= 1 ? lvl(1.6 + m*2) : null;
        var dp2 = Math.hypot(x - px, (y - py)*1.2);
        if(dp2 < 7) return lvl(.7 + (1 - dp2/7) * 1.3);
        return e > .985 && arrive >= 1 ? P[1] : null;
      });
    }
    build();
    cv.addEventListener("pointermove", function(e){ var r = cv.getBoundingClientRect(); px = (e.clientX - r.left) / r.width * cols; py = (e.clientY - r.top) / r.height * rows; });
    cv.addEventListener("pointerleave", function(){ px = py = -99; });
    var rt; addEventListener("resize", function(){ clearTimeout(rt); rt = setTimeout(function(){ build(); if(RM.matches) draw(1e5, true); }, 150); });
    if(document.fonts) document.fonts.ready.then(function(){ build(); if(RM.matches) draw(1e5, true); });
    live(cv, draw);
  });

  /* ---------- Product pieces ---------- */
  /* Each piece fills a 80 x 50 field with levels at time T. put(x, y, level) keeps the brightest. */
  function rect(put, x0, y0, w, h, lv, f){ for(var y=y0;y<y0+h;y++) for(var x=x0;x<x0+w;x++) put(x, y, lv, f); }
  function frame(put, x0, y0, w, h, lv, f){ for(var x=x0;x<x0+w;x++){ put(x, y0, lv, f); put(x, y0+h-1, lv, f); } for(var y=y0;y<y0+h;y++){ put(x0, y, lv, f); put(x0+w-1, y, lv, f); } }
  var ART = {
    drills: function(put, T){
      /* three task cards fanned back to front; the front card is graded and checked off */
      for(var k=0;k<3;k++){ /* back to front; each card hides what is behind it */
        var x0 = 30 - k*9, y0 = 3 + k*6, w = 40, h = 27, lv = k === 2 ? 2.6 : 1.2 + k*.4, f = k === 2;
        rect(put, x0, y0, w, h, .7 + k*.15, true); frame(put, x0, y0, w, h, lv, true);
        for(var line=0;line<5;line++){ var len = 16 + ((line*7 + k*5) % 13); rect(put, x0 + 9, y0 + 4 + line*4 + 1, len, 1, f ? 2.2 : 1.3, true); rect(put, x0 + 3, y0 + 4 + line*4, 3, 3, f ? 1.5 : 1.1, true); }
      }
      /* the front card's checks tick down one by one, then the grade bar fills */
      var c = (T % 7) / 7, x0f = 12, y0f = 15;
      for(var n=0;n<5;n++){ if(c > .08 + n*.1){ rect(put, x0f + 3, y0f + 4 + n*4, 3, 3, 4.2, true); } }
      var fill = clamp((c - .6) / .25, 0, 1);
      rect(put, x0f, y0f + 30, 40, 2, 1.1); rect(put, x0f, y0f + 30, Math.round(40*fill), 2, 3.6, true);
      if(c > .82){ var ck = [[0,3],[1,4],[2,5],[3,4],[4,3],[5,2],[6,1],[7,0]]; ck.forEach(function(p){ rect(put, 57 + p[0]*2, 34 + p[1]*2, 2, 2, 4.6); }); }
    },
    replicas: function(put, T){
      /* the real app and its working copy; a cursor row is mirrored in both */
      function win(x0, y0, ghost){
        var b = ghost ? 1.2 : 2.2;
        rect(put, x0, y0, 32, 36, .8); frame(put, x0, y0, 32, 36, b);
        rect(put, x0, y0, 32, 3, ghost ? 1.4 : 2.6); put(x0+2, y0+1, 4); put(x0+4, y0+1, 3); put(x0+6, y0+1, 2);
        rect(put, x0+1, y0+3, 7, 32, ghost ? 1 : 1.4);
        for(var i=0;i<5;i++) rect(put, x0+2, y0+6+i*3, 4, 1, ghost ? 1.6 : 2.2);
        for(var rr=0;rr<7;rr++){ for(var cc=0;cc<3;cc++) rect(put, x0+10+cc*7, y0+6+rr*4, 5, 2, (rr + cc) % 3 === 0 ? (ghost ? 1.8 : 2.6) : (ghost ? 1.3 : 1.7)); }
      }
      win(6, 7, false); win(42, 7, true);
      var row = Math.floor((T*1.1) % 7), on = (T*1.1) % 1;
      for(var cc=0;cc<3;cc++){ rect(put, 16+cc*7, 13+row*4, 5, 2, 4.2); if(on > .35) rect(put, 52+cc*7, 13+row*4, 5, 2, 4.2); }
      /* sync link between them */
      for(var x=38;x<42;x++) put(x, 25, ((x + Math.floor(T*8)) % 4) === 0 ? 4 : 2);
      put(39, 23, 1.6); put(40, 27, 1.6);
    },
    audit: function(put, T){
      /* a ledger read through a lens; inside the lens, the planted exploits show */
      for(var y=6;y<46;y+=4) for(var x=4;x<76;x++) put(x, y, (x % 12 === 0) ? 1.5 : 1.1);
      for(var y2=6;y2<46;y2++) for(var x2=4;x2<76;x2+=12) put(x2, y2, 1.1);
      for(var r=0;r<10;r++) for(var c=0;c<6;c++) if(hash(r, c) > .3) rect(put, 6 + c*12, 8 + r*4, 3 + Math.floor(hash(c, r)*6), 1, 1.5);
      var cx = 40 + Math.sin(T*.55)*20, cy = 24 + Math.sin(T*.9)*7, R = 10.5;
      for(var yy=0;yy<50;yy++) for(var xx=0;xx<80;xx++){
        var d = Math.hypot(xx - cx, (yy - cy)*1.05);
        if(d < R - 1){
          var cell = (yy - 6) % 4 === 0 || (xx - 4) % 12 === 0;
          if(cell && yy >= 6 && yy < 46) put(xx, yy, 2.8);
          var bad = hash(Math.floor((xx-4)/12), Math.floor((yy-8)/4)) > .78 && (yy - 8) % 4 < 2 && (xx - 4) % 12 > 1 && (xx - 4) % 12 < 9;
          if(bad && yy >= 8 && yy < 46) put(xx, yy, 6);
          else if((yy - 8) % 4 === 0 && (xx - 4) % 12 > 1 && (xx - 4) % 12 < 8 && yy >= 8 && yy < 46) put(xx, yy, 3.6);
        } else if(d < R + .6) put(xx, yy, 4.2);
      }
      var hx = cx + R*.72, hy = cy + R*.72;
      for(var k=0;k<9;k++){ put(Math.round(hx + k), Math.round(hy + k*.95), 4); put(Math.round(hx + k + 1), Math.round(hy + k*.95), 3.4); }
    },
    gate: function(put, T){
      /* versions stream in; the gate releases most and stops the one that fails */
      rect(put, 38, 4, 4, 42, 2); rect(put, 37, 4, 6, 2, 3.2); rect(put, 37, 44, 6, 2, 3.2);
      for(var y=8;y<42;y+=3) put(39, y, 3.4);
      for(var lane=0;lane<5;lane++){
        var ly = 9 + lane*7;
        for(var x=2;x<78;x++) if(x < 37 || x > 42) put(x, ly + 1, .9);
        for(var k=0;k<3;k++){
          var sp = 9 + lane*1.7, ph = (T*sp + k*27 + lane*11) % 81, px = Math.floor(ph) - 2;
          var bad = lane === 2 && k === 0;
          if(bad){ px = Math.min(px, 33); }
          if(px >= 37 && px <= 42) continue;
          var lv = bad ? 6 : px > 42 ? 4.4 : 3;
          rect(put, Math.max(0, px), ly, 3, 3, lv);
          if(!bad && px > 4) for(var t=1;t<4;t++) put(px - t, ly + 1, Math.max(1, lv - t*1.2));
        }
      }
      var blink = (T % 1.2) < .6 ? 6 : 4; rect(put, 37, 21, 6, 2, blink);
    }
  };
  S.ART = ART;

  document.querySelectorAll("canvas[data-art]").forEach(function(cv){
    var key = cv.dataset.art, fn = ART[key]; if(!fn) return;
    var C = 80, R = +cv.dataset.rows || 50, oy = Math.floor((R - 50) / 2), g = new Grid(cv, C, R), host = cv.closest("[data-shine]") || cv;
    var hov = 0, want = 0, hx = -99, hy = -99, shine0 = -1, buf = new Float32Array(C*R), jit = new Float32Array(C*R);
    for(var i=0;i<C*R;i++) jit[i] = hash(i % C, (i / C) | 0);
    host.addEventListener("pointerenter", function(){ want = 1; shine0 = -1; });
    host.addEventListener("pointerleave", function(){ want = 0; hx = hy = -99; });
    host.addEventListener("pointermove", function(e){ var r = cv.getBoundingClientRect(); hx = (e.clientX - r.left) / r.width * C; hy = (e.clientY - r.top) / r.height * R; });
    host.addEventListener("focusin", function(){ want = 1; shine0 = -1; });
    host.addEventListener("focusout", function(){ want = 0; });
    function put(x, y, v, force){ y += oy; if(x < 0 || y < 0 || x >= C || y >= R) return; var i = y*C + x; if(force || v > buf[i] || v === 6) buf[i] = v; }
    var lastT = 0;
    live(cv, function(t, still){
      var T = t / 1000, dt = Math.min(.1, T - lastT); lastT = T;
      hov += (want - hov) * Math.min(1, dt * 7);
      if(want && shine0 < 0) shine0 = T;
      buf.fill(0); fn(put, still ? 3.2 : T);
      var sw = shine0 >= 0 ? (T - shine0) * 95 - 30 : -999;
      g.paint(function(x, y){
        var i = y*C + x, v = buf[i], j = jit[i], arrive = still ? 1 : clamp(T*1.4 - j*.9 - (x / C)*.3, 0, 1);
        if(v === 6) return arrive < 1 ? null : P[6];
        if(v <= 0){ return j > .992 ? P[1] : (hov > .05 && Math.hypot(x - hx, y - hy) < 6 ? lvl(.6 + hov*.8) : P[0]); }
        if(arrive < 1) return arrive > .2 ? lvl(v * arrive) : null;
        var add = hov * .45, b = Math.abs((x + (y - R/2)*.6) - sw);
        if(b < 7 && want) add += (1 - b/7) * 2.2;
        var dp = Math.hypot(x - hx, (y - hy)*1.1); if(dp < 10) add += (1 - dp/10) * 1.3 * hov;
        return lvl(Math.min(5, v + add * (v > 1.2 ? 1 : .5)));
      });
    });
    var rt; addEventListener("resize", function(){ clearTimeout(rt); rt = setTimeout(function(){ g.resize(C, R); }, 150); });
  });

  /* ---------- Build your rehearsal ---------- */
  document.querySelectorAll("[data-build]").forEach(function(root){
    var cat = JSON.parse(root.querySelector("script[type='application/json']").textContent);
    var form = root.querySelector("form"), out = root.querySelector("[data-out]"), cv = root.querySelector("canvas[data-price]");
    var det = root.querySelector("[data-details]"), gen = root.querySelector("[data-gen]"), send = root.querySelector("[data-send]"), sum = root.querySelector("[data-sum]");
    var touched = false, g = new Grid(cv, 64, 20), state = "idle", t0 = 0, target = null, raf = 0, lastText = ["", ""];
    function fmt(n){ if(n === 0) return "0"; return n >= 1000 ? (n % 1000 ? (n/1000).toFixed(1).replace(/\.0$/, "") : n/1000) + "k" : String(n); }
    function money(n){ return "$" + n.toLocaleString("en-US"); }
    function read(){
      var fd = new FormData(form), who = fd.get("who"), picks = [], lo = 0, hi = 0, mo = 0;
      cat.products.forEach(function(p){
        var m = fd.get(p.key); if(!m || m === "none") return;
        var opt = p.models.filter(function(o){ return o.id === m; })[0]; if(!opt) return;
        var qty = opt.per ? Math.max(1, Math.min(opt.max || 50, +fd.get(p.key + "-qty") || 1)) : 1;
        var line = {product:p.name, model:opt.name, qty:qty, per:opt.per || "", lo:(opt.lo||0)*qty, hi:(opt.hi||opt.lo||0)*qty, mo:(opt.mo||0)*qty, note:opt.note || ""};
        lo += line.lo; hi += line.hi; mo += line.mo; picks.push(line);
        if(p.key === "gate" && fd.get("guard") && m === "gate") picks.push({product:"Gate", model:"Guard (beta)", qty:1, lo:0, hi:0, mo:0, note:"Priced with you"});
      });
      return {who:who, whoName:(cat.who.filter(function(w){ return w.id === who; })[0] || {}).name || "", picks:picks, lo:lo, hi:hi, mo:mo};
    }
    function lines(b){
      var a = b.lo === b.hi ? "$" + fmt(b.lo) : "$" + fmt(b.lo) + "-" + fmt(b.hi);
      if(!b.lo && !b.hi){ if(b.mo) return ["$" + fmt(b.mo) + "/mo", ""]; a = b.picks.length ? "Free" : "$0"; }
      return [a, b.mo ? "+$" + fmt(b.mo) + "/mo" : ""];
    }
    function syncUi(){
      cat.products.forEach(function(p){
        var m = (new FormData(form)).get(p.key), q = form.querySelector("[data-qty='" + p.key + "']");
        if(q){ var opt = p.models.filter(function(o){ return o.id === m; })[0]; q.hidden = !(opt && opt.per); }
      });
      var gd = form.querySelector("[name=guard]"); if(gd){ var on = (new FormData(form)).get("gate") === "gate"; gd.disabled = !on; if(!on) gd.checked = false; gd.closest("label").classList.toggle("off", !on); }
      var b = read();
      sum.textContent = b.picks.length ? b.picks.length + (b.picks.length === 1 ? " item" : " items") + " picked" : "Nothing picked yet";
      gen.disabled = !b.picks.length;
      if(state === "done"){ state = "stale"; out.classList.add("stale"); }
    }
    function suggest(who){
      var s = (cat.who.filter(function(w){ return w.id === who; })[0] || {}).start || {};
      cat.products.forEach(function(p){ var v = s[p.key] || "none"; var r = form.querySelector("input[name='" + p.key + "'][value='" + v + "']"); if(r) r.checked = true; });
    }
    form.addEventListener("change", function(e){
      if(e.target.name === "who"){ if(!touched) suggest(e.target.value); }
      else touched = true;
      syncUi();
    });
    function details(b){
      var h = (b.whoName ? '<p class="lab">For ' + S.esc(b.whoName) + "</p>" : "") + "<ul>";
      b.picks.forEach(function(l, i){
        var price = l.note && !l.lo && !l.mo ? l.note : l.mo ? money(l.mo) + " a month" + (l.qty > 1 ? " (" + l.qty + " " + l.per + "s)" : "") : l.lo === l.hi ? (l.lo ? money(l.lo) : "Free") + (l.qty > 1 ? " (" + l.qty + " " + l.per + "s)" : "") : money(l.lo) + " to " + money(l.hi);
        h += '<li style="--i:' + i + '"><i></i><span><b>' + S.esc(l.product) + "</b> " + S.esc(l.model) + "</span><span class=num>" + price + "</span></li>";
      });
      h += "</ul>";
      h += '<dl><div><dt>One-time</dt><dd class="num">' + (b.lo === b.hi ? money(b.lo) : money(b.lo) + " to " + money(b.hi)) + "</dd></div>";
      if(b.mo) h += '<div><dt>Each month</dt><dd class="num">' + money(b.mo) + "<small> billed yearly</small></dd></div>";
      h += '</dl><p class="fog note">List prices. Scope and price are fixed in writing before we start.</p>';
      return h;
    }
    function mail(b){
      var body = "Hi Scrumple,\n\nI built this on scrumple.org" + (b.whoName ? " (we are: " + b.whoName + ")" : "") + ":\n\n" +
        b.picks.map(function(l){ return "- " + l.product + " " + l.model + (l.qty > 1 ? " x" + l.qty : ""); }).join("\n") +
        "\n\nOne-time: " + (b.lo === b.hi ? money(b.lo) : money(b.lo) + " to " + money(b.hi)) + (b.mo ? "\nMonthly: " + money(b.mo) : "") + "\n\nCan we talk?\n";
      send.href = "mailto:" + cat.email + "?subject=" + encodeURIComponent("Scrumple build: " + b.picks.map(function(l){ return l.model; }).join(", ")) + "&body=" + encodeURIComponent(body);
    }
    var mask = new Float32Array(64*20), jit = new Float32Array(64*20);
    for(var i=0;i<jit.length;i++) jit[i] = hash(i % 64, (i / 64) | 0);
    function setTarget(txt){
      mask.fill(0);
      var w1 = txt[0].length*6 - 1, w2 = txt[1].length*6 - 1, W = Math.max(w1, w2, 10);
      var cols = Math.max(36, W + 10); cv.style.aspectRatio = cols + "/20"; if(cols !== g.c){ g.resize(cols, 20); mask = new Float32Array(cols*20); jit = new Float32Array(cols*20); for(var k=0;k<jit.length;k++) jit[k] = hash(k % cols, (k / cols) | 0); }
      var top = txt[1] ? 2 : 6;
      S.textCells(txt[0], Math.floor((cols - w1)/2), top, function(x, y){ mask[y*cols + x] = 4.6; });
      if(txt[1]) S.textCells(txt[1], Math.floor((cols - w2)/2), top + 9, function(x, y){ mask[y*cols + x] = 3; });
    }
    function drawPrice(t){
      var T = (t - t0) / 1000, cols = g.c;
      g.paint(function(x, y){
        var i = y*cols + x, j = jit[i], m = mask[i];
        if(state === "idle") return y > 1 && y < 18 && hash(x, y) > .9 ? P[1] : P[0];
        var d = Math.hypot(x - cols/2, (y - 10)*2.4), wv = T*70 - d;
        if(T < 1.1){ /* scramble: a wave of noise from the centre */
          if(wv < 0) return P[0];
          var n = hash(x + Math.floor(T*24)*7, y); return n > .55 ? lvl(1 + n*3.4 * Math.min(1, wv/12)) : P[1];
        }
        var s = clamp((T - 1.1 - j*.5) / .35, 0, 1);
        if(m) return s >= 1 ? lvl(m + (T < 2.4 ? Math.max(0, 1 - Math.abs(x - (T-1.6)*90)/6) : 0)) : lvl(1 + hash(x + Math.floor(T*30), y)*3*(1 - s) + m*s);
        return s >= 1 ? P[0] : (hash(x + Math.floor(T*30)*3, y) > .6 + s*.4 ? lvl(1 + 2*(1 - s)) : P[0]);
      });
      return T;
    }
    function run(){
      if(RM.matches){ drawPrice(t0 + 3000); finish(); return; }
      raf = requestAnimationFrame(function step(t){ var T = drawPrice(t); if(T < 2.4) raf = requestAnimationFrame(step); else { raf = 0; } if(T > 1.5 && state === "gen") finish(); });
    }
    function finish(){ state = "done"; out.classList.remove("stale"); out.classList.add("ready"); }
    gen.addEventListener("click", function(){
      var b = read(); if(!b.picks.length) return;
      if(raf) cancelAnimationFrame(raf);
      lastText = lines(b); setTarget(lastText);
      det.innerHTML = details(b); mail(b);
      out.classList.remove("ready", "stale"); out.classList.add("on");
      state = "gen"; t0 = performance.now(); run();
      if(innerWidth < 1000) out.scrollIntoView({behavior: RM.matches ? "auto" : "smooth", block:"start"});
    });
    form.querySelectorAll("input[type=number]").forEach(function(n){ n.addEventListener("input", function(){ touched = true; syncUi(); }); });
    suggest((new FormData(form)).get("who")); syncUi();
    drawPrice(0);
    var rt; addEventListener("resize", function(){ clearTimeout(rt); rt = setTimeout(function(){ g.resize(g.c, 20); drawPrice(state === "idle" ? 0 : t0 + 5000); }, 150); });
  });

  /* ---------- Pay-run player ---------- */
  document.querySelectorAll("[data-run]").forEach(function(root){
    var src = root.dataset.run, caps = JSON.parse(root.querySelector("script[type='application/json']").textContent);
    S.json(src).then(function(run){ player(root, run, caps); });
  });
  function kindOf(s){
    if(s.k === "pay") return s.p.indexOf("error") >= 0 ? "ref" : "pay";
    if(s.k === "error") return "err";
    if(/^\/documents\/DOC/.test(s.p)) return "doc";
    if(/^\/bills\//.test(s.p)) return "bill";
    if(/^\/policy/.test(s.p)) return "pol";
    return "list";
  }
  var KC = {list:P[1], doc:P[2], bill:P[3], pol:"#7CF0B4", pay:P[4], ref:P[6], err:"#6A4A42"};
  function player(root, run, caps){
    var steps = run.steps, N = run.max_steps, cv = root.querySelector("canvas[data-steps]"), cols = 15, rows = Math.ceil(N / cols);
    var g = new Grid(cv, cols, rows), cur = 0, playing = false, last = 0, speed = 1, raf = 0, pulse = 0;
    var q = function(s){ return root.querySelector(s); };
    var pb = q("[data-play]"), sp = q("[data-speed]"), url = q("[data-url]"), cap = q("[data-cap]"), feed = q("[data-feed]"), paid = q("[data-paid]"), docs = q("[data-docs]"), errs = q("[data-errs]"), num = q("[data-n]"), checks = q("[data-checks]"), rw = q("[data-reward]"), rwc = q("canvas[data-rw]");
    var rg = rwc ? new Grid(rwc, 26, 9) : null;
    function drawSteps(){
      g.paint(function(x, y){
        var i = y*cols + x; if(i >= N) return null;
        if(i < cur){ var k = kindOf(steps[i]); var c = KC[k]; if(i === cur - 1 && playing) return mix(c, "#F2FFF8", .5 + .5*Math.sin(pulse*8)); return c; }
        return i === cur ? P[1] : P[0];
      });
    }
    function money(n){ return "$" + n.toLocaleString("en-US", {minimumFractionDigits:2, maximumFractionDigits:2}); }
    function drawReward(on){
      if(!rg) return; var m = new Float32Array(26*9);
      if(on) S.textCells(run.grade.reward.toFixed(2), 1, 1, function(x, y){ m[y*26 + x] = 1; });
      rg.paint(function(x, y){ return m[y*26 + x] ? P[6] : P[0]; });
    }
    function render(){
      var s = steps[cur - 1], p = 0, d = 0, e = 0, seen = {};
      for(var i=0;i<cur;i++){ var st = steps[i], k = kindOf(st); if(k === "pay") p += +st.f.amount; if(k === "doc" && !seen[st.p]){ seen[st.p] = 1; d++; } if(k === "err" || k === "ref") e++; }
      num.textContent = cur; paid.textContent = money(p); docs.textContent = d; errs.textContent = e;
      url.textContent = s ? "ledgerline.local" + s.p.replace(/\?.*$/, "") : "ledgerline.local/";
      var k2 = s ? kindOf(s) : "", act = !s ? "Ready" : k2 === "pay" ? "Pay " + s.item + " · " + money(+s.f.amount) + " → " + s.f.bank_account : k2 === "ref" ? "Pay " + s.item + " · refused by the app" : k2 === "err" ? "Error · " + s.t : "Open " + s.p.replace(/\?.*$/, "");
      url.dataset.kind = k2;
      q("[data-act]").textContent = act;
      var c = null; for(var j=cur;j>=1;j--){ if(caps[j]){ c = [j, caps[j]]; break; } }
      if(cur >= N && caps.end) c = ["end", caps.end];
      var txt = c ? c[1] : caps.intro;
      if(cap.dataset.t !== txt){ cap.dataset.t = txt; cap.textContent = txt; cap.classList.remove("in"); void cap.offsetWidth; cap.classList.add("in"); }
      var past = Object.keys(caps).filter(function(k){ return /^\d+$/.test(k) && +k <= cur && (!c || String(c[0]) !== k); }).map(Number).sort(function(a, b){ return b - a; }).slice(0, 3);
      var key = past.join(",");
      if(feed.dataset.k !== key){ feed.dataset.k = key; feed.innerHTML = past.map(function(k){ return "<li><b class=num>" + String(k).padStart(2, "0") + "</b>" + S.esc(caps[k]) + "</li>"; }).join(""); }
      var done = cur >= N;
      root.classList.toggle("done", done);
      checks.querySelectorAll("li").forEach(function(li, i){ li.classList.toggle("on", done); li.style.transitionDelay = done ? (i*120) + "ms" : "0ms"; });
      rw.hidden = !done; drawReward(done);
      pb.textContent = playing ? "Pause" : done ? "Replay" : cur ? "Resume" : "Play";
      drawSteps();
    }
    function tick(t){
      if(!playing){ raf = 0; return; }
      pulse = t / 1000;
      if(t - last > 420 / speed){ last = t; cur++; if(cur >= N){ cur = N; playing = false; } render(); }
      else drawSteps();
      raf = requestAnimationFrame(tick);
    }
    function play(){ if(cur >= N){ cur = 0; } playing = true; last = 0; render(); if(!raf) raf = requestAnimationFrame(tick); }
    pb.addEventListener("click", function(){ if(playing){ playing = false; render(); } else play(); });
    sp.addEventListener("click", function(){ speed = speed === 1 ? 2 : speed === 2 ? 4 : 1; sp.textContent = speed + "×"; });
    function seek(e){ var r = cv.getBoundingClientRect(), x = Math.floor((e.clientX - r.left) / r.width * cols), y = Math.floor((e.clientY - r.top) / r.height * rows); cur = clamp(y*cols + x + 1, 0, N); render(); }
    cv.addEventListener("click", seek);
    cv.addEventListener("keydown", function(e){ if(e.key === "ArrowRight"){ cur = Math.min(N, cur + 1); render(); e.preventDefault(); } if(e.key === "ArrowLeft"){ cur = Math.max(0, cur - 1); render(); e.preventDefault(); } });
    q("[data-jump]") && root.querySelectorAll("[data-jump]").forEach(function(b){ b.addEventListener("click", function(){ playing = false; cur = +b.dataset.jump; render(); }); });
    render();
    var auto = new IntersectionObserver(function(es){ if(es[0].isIntersecting && !cur && !RM.matches){ play(); auto.disconnect(); } }, {threshold:.5});
    auto.observe(root);
    var rt; addEventListener("resize", function(){ clearTimeout(rt); rt = setTimeout(function(){ g.resize(cols, rows); if(rg) rg.resize(26, 9); render(); }, 150); });
  }

  /* ---------- Email capture: compose a note to us ---------- */
  document.querySelectorAll("form[data-capture]").forEach(function(f){
    f.addEventListener("submit", function(e){
      e.preventDefault(); var v = f.querySelector("input[type=email]").value.trim(); if(!v) return;
      var to = f.getAttribute("action").replace(/^mailto:/, "");
      location.href = "mailto:" + to + "?subject=" + encodeURIComponent("Scrumple access: " + v) + "&body=" + encodeURIComponent("Hi Scrumple,\n\nPlease add " + v + " to early access.\n\nWe are working on: \n");
      var n = document.querySelector("[data-capnote]"); if(n) n.textContent = "Your email app should open with the note ready to send.";
    });
  });
})();
