/* Scrumple site kit: pointer light, square pictures that resolve, videos, reveal, menu */
(function(){
  "use strict";
  var RM = matchMedia("(prefers-reduced-motion: reduce)");
  var S = window.Scrumple = window.Scrumple || {};
  S.rm = RM;

  /* Pointer light */
  document.addEventListener("pointermove", function(e){
    var t = e.target.closest && e.target.closest(".lit");
    if(!t) return;
    var r = t.getBoundingClientRect();
    t.style.setProperty("--px", ((e.clientX - r.left) / r.width * 100) + "%");
    t.style.setProperty("--py", ((e.clientY - r.top) / r.height * 100) + "%");
  }, {passive:true});

  /* Menu */
  var mb = document.querySelector(".menu-b"), dr = document.querySelector(".drawer");
  if(mb && dr) mb.addEventListener("click", function(){
    var open = dr.classList.toggle("open");
    mb.setAttribute("aria-expanded", open ? "true" : "false");
  });

  /* Square-dot pictures: the dots are made from the picture itself */
  var STOPS = [[0,[10,20,15]],[.10,[12,38,26]],[.35,[14,96,58]],[.65,[47,210,131]],[.85,[124,240,180]],[1,[226,255,240]]];
  function ramp(v){
    for(var i=1;i<STOPS.length;i++){ if(v<=STOPS[i][0]){ var a=STOPS[i-1],b=STOPS[i],t=(v-a[0])/(b[0]-a[0]);
      return "rgb("+[0,1,2].map(function(k){return Math.round(a[1][k]+(b[1][k]-a[1][k])*t);}).join(",")+")"; } }
    return "rgb(226,255,240)";
  }
  S.ramp = ramp;
  function dotsFrom(img, c, r, cell){
    var sm = document.createElement("canvas"); sm.width = c; sm.height = r;
    var sx = sm.getContext("2d", {willReadFrequently:true});
    var iw = img.naturalWidth || img.videoWidth, ih = img.naturalHeight || img.videoHeight;
    var want = c / r, have = iw / ih, cw = iw, ch = ih, ox = 0, oy = 0;
    if(have > want){ cw = ih * want; ox = (iw - cw) / 2; } else { ch = iw / want; oy = (ih - ch) / 2; }
    sx.drawImage(img, ox, oy, cw, ch, 0, 0, c, r);
    var d; try { d = sx.getImageData(0, 0, c, r).data; } catch(err){ return null; }
    var out = document.createElement("canvas"); out.width = c * cell; out.height = r * cell;
    var ox2 = out.getContext("2d"); ox2.fillStyle = "#040706"; ox2.fillRect(0, 0, out.width, out.height);
    var lo = 1, hi = 0, L = new Float32Array(c * r);
    for(var i=0;i<c*r;i++){ var l = (0.2126*d[i*4] + 0.7152*d[i*4+1] + 0.0722*d[i*4+2]) / 255; L[i] = l; if(l<lo) lo=l; if(l>hi) hi=l; }
    var span = Math.max(.2, hi - lo);
    for(var y=0;y<r;y++) for(var x=0;x<c;x++){
      var v = Math.pow(Math.min(1, Math.max(0, (L[y*c+x] - lo) / span)), .85);
      var q = cell * (.22 + .62 * v);
      ox2.fillStyle = ramp(v);
      ox2.fillRect(x*cell + (cell-q)/2, y*cell + (cell-q)/2, q, q);
    }
    return out;
  }
  var pics = [], raf = 0;
  function setupPic(b){
    var c = +b.dataset.cols || 112, r = +b.dataset.rows || 70, img = b.querySelector("img,video"), cv = b.querySelector("canvas");
    if(!img || !cv) return;
    var o = {b:b, c:c, r:r, img:img, cv:cv, h:new Float32Array(c*r), j:Float32Array.from({length:c*r}, function(){return Math.random()*9;}), at:[c/2, r/2], R:0, open:false, ready:false, max:Math.hypot(c,r)+12, warm:false};
    function go(){
      if(o.ready) return;
      var cell = Math.max(8, Math.min(16, Math.round(1600 / c)));
      var dot = dotsFrom(img, c, r, cell); if(!dot) return;
      cv.width = dot.width; cv.height = dot.height; o.x = cv.getContext("2d"); o.x.drawImage(dot, 0, 0); o.d = dot; o.s = cell; o.ready = true;
      b.classList.add("ready");
      if(b.dataset.start === "open"){ o.R = o.max; o.h.fill(1); o.x.clearRect(0,0,cv.width,cv.height); o.open = true; }
    }
    if(img.tagName === "VIDEO"){ if(img.readyState >= 2) go(); else img.addEventListener("loadeddata", go); }
    else if(img.complete && img.naturalWidth) go(); else img.addEventListener("load", go);
    var host = b.closest(".lit") || b;
    host.addEventListener("pointerenter", function(e){ var rr = b.getBoundingClientRect(); S.held = o;
      if(o.R < 6) o.at = [Math.max(0,Math.min(c,(e.clientX-rr.left)/rr.width*c)), Math.max(0,Math.min(r,(e.clientY-rr.top)/rr.height*r))];
      o.open = true; kick(); });
    host.addEventListener("pointerleave", function(){ if(S.held === o) S.held = null; if(b.dataset.start !== "open"){ o.open = false; kick(); } });
    pics.push(o);
  }
  function kick(){ if(!raf) raf = requestAnimationFrame(tick); }
  function tick(){
    raf = 0; var live = false;
    for(var p=0;p<pics.length;p++){ var o = pics[p]; if(!o.ready) continue;
      var R0 = o.R; o.R = Math.max(0, Math.min(o.max, o.R + (o.open ? 2.1 : -2.4)));
      if(o.R === R0 && !o.warm) continue; var warm = false, s = o.s;
      for(var y=0;y<o.r;y++) for(var x=0;x<o.c;x++){
        var i = y*o.c+x, t = Math.hypot(x-o.at[0], y-o.at[1]) + o.j[i] < o.R ? 1 : 0, h = o.h[i];
        if(h === t) continue;
        var n = h + (t-h)*.16; if(Math.abs(n-t) < .03) n = t; o.h[i] = n; if(n !== t) warm = true;
        var X = x*s, Y = y*s; o.x.clearRect(X, Y, s, s);
        if(n < 1){ o.x.drawImage(o.d, X, Y, s, s, X, Y, s, s); if(n > 0){ var q = s*n; o.x.clearRect(X+(s-q)/2, Y+(s-q)/2, q, q); } }
      }
      o.warm = warm; if(warm || (o.R !== 0 && o.R !== o.max)) live = true;
    }
    if(live) kick();
  }
  S.openPic = function(b, open){ var o = pics.find(function(p){return p.b === b;}); if(o){ o.open = open; kick(); } };
  document.querySelectorAll(".rs").forEach(setupPic);

  /* Auto cycle: one visible picture opens at a time */
  var vis = new Set();
  var io = new IntersectionObserver(function(es){ es.forEach(function(e){ if(e.isIntersecting) vis.add(e.target); else vis.delete(e.target); }); }, {threshold:.35});
  pics.forEach(function(o){ if(o.b.dataset.start !== "open") io.observe(o.b); });
  var k = 0;
  setInterval(function(){
    if(RM.matches || S.held || document.hidden) return;
    var list = pics.filter(function(o){ return vis.has(o.b) && o.ready && o.b.dataset.start !== "open"; });
    if(!list.length) return;
    var o = list[k++ % list.length]; o.at = [o.c*.15, o.r*.6]; o.open = true; kick();
    setTimeout(function(){ if(S.held !== o){ o.open = false; kick(); } }, 3600);
  }, 2600);

  /* Videos: load when near, play while visible, never under reduced motion */
  var vio = new IntersectionObserver(function(es){ es.forEach(function(e){
    var v = e.target;
    if(e.isIntersecting){
      if(!v.dataset.loaded){ v.querySelectorAll("source[data-src]").forEach(function(s){ s.src = s.dataset.src; }); v.load(); v.dataset.loaded = 1; }
      if(!RM.matches && v.classList.contains("auto")){ var pr = v.play(); if(pr && pr.catch) pr.catch(function(){}); }
    } else if(v.classList.contains("auto")) v.pause();
  }); }, {rootMargin:"200px 0px"});
  document.querySelectorAll("video[data-lazy]").forEach(function(v){ v.muted = true; v.playsInline = true; vio.observe(v); });

  /* Reveal */
  var rio = new IntersectionObserver(function(es){ es.forEach(function(e){ if(e.isIntersecting){ e.target.classList.add("in"); rio.unobserve(e.target); } }); }, {rootMargin:"0px 0px -8% 0px"});
  document.querySelectorAll(".rv").forEach(function(el){ rio.observe(el); });

  /* Shared: fetch JSON once */
  var cache = {};
  S.json = function(u){ return cache[u] || (cache[u] = fetch(u).then(function(r){ return r.json(); })); };
  S.esc = function(s){ return String(s).replace(/[&<>"]/g, function(c){ return {"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;"}[c]; }); };
  S.money = function(minor, cur){ var v = (minor/100).toLocaleString("en-US", {minimumFractionDigits:2, maximumFractionDigits:2}); return (cur === "USD" || !cur ? "$" : cur + " ") + v; };
})();
