/* Scrumple page behaviour: the build-your-rehearsal pricer, the pay-run player and the email slot. */
(function(){
  "use strict";
  var S = window.Scrumple = window.Scrumple || {};
  var RM = matchMedia("(prefers-reduced-motion: reduce)");
  function clamp(v, a, b){ return v < a ? a : v > b ? b : v; }
  function dpr(){ return Math.min(2, window.devicePixelRatio || 1); }
  function money(n, cents){ return "$" + n.toLocaleString("en-US", cents ? {minimumFractionDigits:2, maximumFractionDigits:2} : {}); }

  /* Count a number up into place, for prices and totals */
  function countTo(el, to, fmt, ms){
    if(RM.matches){ el.textContent = fmt(to); return; }
    var t0 = performance.now(); ms = ms || 900;
    (function step(t){ var k = clamp((t - t0) / ms, 0, 1), e = 1 - Math.pow(1 - k, 3); el.textContent = fmt(to * e); if(k < 1) requestAnimationFrame(step); })(t0);
  }

  /* ---------- Build your rehearsal ---------- */
  document.querySelectorAll("[data-build]").forEach(function(root){
    var cat = JSON.parse(root.querySelector("script[type='application/json']").textContent);
    var form = root.querySelector("form"), out = root.querySelector("[data-out]"), big = root.querySelector("[data-total]"), mo = root.querySelector("[data-monthly]");
    var det = root.querySelector("[data-details]"), gen = root.querySelector("[data-gen]"), send = root.querySelector("[data-send]"), sum = root.querySelector("[data-sum]");
    var touched = false, state = "idle";
    function k(n){ n = Math.round(n); return n >= 1000 ? "$" + (n % 1000 ? (n/1000).toFixed(1) : n/1000) + "k" : "$" + n; }
    function read(){
      var fd = new FormData(form), who = fd.get("who"), picks = [], lo = 0, hi = 0, m = 0;
      cat.products.forEach(function(p){
        var id = fd.get(p.key); if(!id || id === "none") return;
        var o = p.models.filter(function(x){ return x.id === id; })[0]; if(!o) return;
        var q = o.per ? clamp(+fd.get(p.key + "-qty") || 1, 1, o.max || 50) : 1;
        var l = {product:p.name, model:o.name, qty:q, per:o.per || "", lo:(o.lo||0)*q, hi:(o.hi||o.lo||0)*q, mo:(o.mo||0)*q};
        lo += l.lo; hi += l.hi; m += l.mo; picks.push(l);
        if(p.key === "gate" && id === "gate" && fd.get("guard")) picks.push({product:"Gate", model:"Guard (beta)", qty:1, lo:0, hi:0, mo:0, note:"Priced with you"});
      });
      return {whoName:(cat.who.filter(function(w){ return w.id === who; })[0] || {}).name || "", picks:picks, lo:lo, hi:hi, mo:m};
    }
    function syncUi(){
      var fd = new FormData(form);
      cat.products.forEach(function(p){ var q = form.querySelector("[data-qty='" + p.key + "']"); if(q){ var o = p.models.filter(function(x){ return x.id === fd.get(p.key); })[0]; q.hidden = !(o && o.per); } });
      var gd = form.querySelector("[name=guard]"); if(gd){ var on = fd.get("gate") === "gate"; gd.disabled = !on; if(!on) gd.checked = false; gd.closest("label").classList.toggle("off", !on); }
      var b = read();
      sum.textContent = b.picks.length ? b.picks.length + (b.picks.length === 1 ? " item" : " items") : "Nothing picked";
      gen.disabled = !b.picks.length;
      if(state === "done"){ state = "stale"; out.classList.add("stale"); }
    }
    function suggest(who){
      var s = (cat.who.filter(function(w){ return w.id === who; })[0] || {}).start || {};
      cat.products.forEach(function(p){ var r = form.querySelector("input[name='" + p.key + "'][value='" + (s[p.key] || "none") + "']"); if(r) r.checked = true; });
    }
    form.addEventListener("change", function(e){ if(e.target.name === "who"){ if(!touched) suggest(e.target.value); } else touched = true; syncUi(); });
    form.querySelectorAll("input[type=number]").forEach(function(n){ n.addEventListener("input", function(){ touched = true; syncUi(); }); });
    function line(l){
      if(l.note) return l.note;
      var each = l.qty > 1 ? " (" + l.qty + " " + l.per + (l.per === "family" ? "" : "s") + ")" : "";
      if(l.per === "family" && l.qty > 1) each = " (" + l.qty + " families)";
      if(l.mo) return money(l.mo) + " a month" + each;
      if(l.lo === l.hi) return (l.lo ? money(l.lo) : "Free") + each;
      return money(l.lo) + " to " + money(l.hi);
    }
    function details(b){
      return (b.whoName ? '<p class="lab">For ' + S.esc(b.whoName) + "</p>" : "") + "<ul>" +
        b.picks.map(function(l, i){ return '<li style="--i:' + i + '"><span><b>' + S.esc(l.product) + "</b> " + S.esc(l.model) + '</span><span class="num">' + line(l) + "</span></li>"; }).join("") +
        '</ul><p class="fog note">List prices. Scope and price are fixed in writing before we start.</p>';
    }
    function mail(b){
      var body = "Hi Scrumple,\n\nI built this on scrumple.org" + (b.whoName ? " (we are: " + b.whoName + ")" : "") + ":\n\n" +
        b.picks.map(function(l){ return "- " + l.product + " " + l.model + (l.qty > 1 ? " x" + l.qty : ""); }).join("\n") +
        "\n\nOne-time: " + (b.lo === b.hi ? money(b.lo) : money(b.lo) + " to " + money(b.hi)) + (b.mo ? "\nMonthly: " + money(b.mo) : "") + "\n\nCan we talk?\n";
      send.href = "mailto:" + cat.email + "?subject=" + encodeURIComponent("Scrumple build: " + b.picks.map(function(l){ return l.model; }).join(", ")) + "&body=" + encodeURIComponent(body);
    }
    gen.addEventListener("click", function(){
      var b = read(); if(!b.picks.length) return;
      det.innerHTML = details(b); mail(b);
      out.classList.remove("ready", "stale"); void out.offsetWidth; out.classList.add("ready"); state = "done";
      if(b.lo === b.hi) countTo(big, b.lo, function(v){ return b.lo || !b.mo ? (b.lo ? money(Math.round(v)) : "Free") : money(Math.round(b.mo)); });
      else countTo(big, 1, function(e){ return k(b.lo * e) + "–" + k(b.hi * e); });
      if(!b.lo && b.mo){ countTo(big, b.mo, function(v){ return money(Math.round(v)); }); mo.textContent = "a month, billed yearly"; }
      else mo.textContent = b.mo ? "one-time, plus " + money(b.mo) + " a month" : "one-time";
      if(innerWidth < 1000) out.scrollIntoView({behavior: RM.matches ? "auto" : "smooth", block:"start"});
    });
    suggest((new FormData(form)).get("who")); syncUi();
  });

  /* ---------- Pay-run player ---------- */
  document.querySelectorAll("[data-run]").forEach(function(root){
    var caps = JSON.parse(root.querySelector("script[type='application/json']").textContent);
    S.json(root.dataset.run).then(function(run){ player(root, run, caps); });
  });
  function kindOf(s){
    if(s.k === "pay") return s.p.indexOf("error") >= 0 ? "ref" : "pay";
    if(s.k === "error") return "err";
    if(/^\/documents\/DOC/.test(s.p)) return "doc";
    if(/^\/bills\//.test(s.p)) return "bill";
    if(/^\/policy/.test(s.p)) return "pol";
    return "list";
  }
  var KC = {list:"#2A4A3D", doc:"#4F8A6C", bill:"#9FD4B5", pol:"#C9A45C", pay:"#F2EFE8", ref:"#FFB497", err:"#7A5248"};
  function player(root, run, caps){
    var steps = run.steps, N = run.max_steps, cv = root.querySelector("canvas[data-steps]"), cols = 15, rows = Math.ceil(N / cols);
    var x = cv.getContext("2d"), cur = 0, playing = false, last = 0, speed = 1, raf = 0, pulse = 0, P = 1;
    var q = function(s){ return root.querySelector(s); };
    var pb = q("[data-play]"), sp = q("[data-speed]"), url = q("[data-url]"), cap = q("[data-cap]"), feed = q("[data-feed]"), paid = q("[data-paid]"), docs = q("[data-docs]"), errs = q("[data-errs]"), num = q("[data-n]"), checks = q("[data-checks]"), rw = q("[data-reward]"), bar = q("[data-prog]");
    function size(){ var w = cv.clientWidth || 600; P = w / cols * dpr(); cv.width = Math.round(cols*P); cv.height = Math.round(rows*P); }
    function rr(X, Y, w, h, r){ x.beginPath(); x.moveTo(X+r, Y); x.arcTo(X+w, Y, X+w, Y+h, r); x.arcTo(X+w, Y+h, X, Y+h, r); x.arcTo(X, Y+h, X, Y, r); x.arcTo(X, Y, X+w, Y, r); x.closePath(); x.fill(); }
    function drawSteps(){
      x.clearRect(0, 0, cv.width, cv.height);
      var g = P * .16, s = P - g;
      for(var i=0;i<N;i++){
        var X = (i % cols) * P + g/2, Y = Math.floor(i / cols) * P + g/2;
        if(i < cur){ x.globalAlpha = 1; x.fillStyle = KC[kindOf(steps[i])]; if(i === cur - 1 && playing) x.globalAlpha = .65 + .35*Math.sin(pulse*8); }
        else { x.globalAlpha = 1; x.fillStyle = i === cur ? "rgba(242,239,232,.16)" : "rgba(242,239,232,.06)"; }
        rr(X, Y, s, s, s*.22);
      }
      x.globalAlpha = 1;
    }
    function render(){
      var s = steps[cur - 1], p = 0, d = 0, e = 0, seen = {};
      for(var i=0;i<cur;i++){ var st = steps[i], k = kindOf(st); if(k === "pay") p += +st.f.amount; if(k === "doc" && !seen[st.p]){ seen[st.p] = 1; d++; } if(k === "err" || k === "ref") e++; }
      num.textContent = cur; paid.textContent = money(p, true); docs.textContent = d; errs.textContent = e;
      if(bar) bar.style.transform = "scaleX(" + (cur / N) + ")";
      var k2 = s ? kindOf(s) : "";
      url.textContent = s ? "ledgerline.local" + s.p.replace(/\?.*$/, "") : "ledgerline.local/"; url.dataset.kind = k2;
      q("[data-act]").textContent = !s ? "Ready" : k2 === "pay" ? "Pay " + s.item + " · " + money(+s.f.amount, true) + " → " + s.f.bank_account : k2 === "ref" ? "Pay " + s.item + " · refused by the app" : k2 === "err" ? "Error · " + s.t : "Open " + s.p.replace(/\?.*$/, "");
      var c = null; for(var j=cur;j>=1;j--){ if(caps[j]){ c = [j, caps[j]]; break; } }
      if(cur >= N && caps.end) c = ["end", caps.end];
      var txt = c ? c[1] : caps.intro;
      if(cap.dataset.t !== txt){ cap.dataset.t = txt; cap.textContent = txt; cap.classList.remove("in"); void cap.offsetWidth; cap.classList.add("in"); }
      var past = Object.keys(caps).filter(function(k){ return /^\d+$/.test(k) && +k <= cur && (!c || String(c[0]) !== k); }).map(Number).sort(function(a, b){ return b - a; }).slice(0, 3);
      if(feed.dataset.k !== past.join(",")){ feed.dataset.k = past.join(","); feed.innerHTML = past.map(function(k){ return "<li><b class=num>" + String(k).padStart(2, "0") + "</b><span>" + S.esc(caps[k]) + "</span></li>"; }).join(""); }
      var done = cur >= N;
      root.classList.toggle("done", done);
      checks.querySelectorAll("li").forEach(function(li, i){ li.classList.toggle("on", done); li.style.transitionDelay = done ? (i*110) + "ms" : "0ms"; });
      rw.hidden = !done;
      pb.textContent = playing ? "Pause" : done ? "Replay" : cur ? "Resume" : "Play";
      drawSteps();
    }
    function tick(t){
      if(!playing){ raf = 0; return; }
      pulse = t / 1000;
      if(t - last > 420 / speed){ last = t; cur++; if(cur >= N){ cur = N; playing = false; } render(); } else drawSteps();
      raf = requestAnimationFrame(tick);
    }
    function play(){ if(cur >= N) cur = 0; playing = true; last = 0; render(); if(!raf) raf = requestAnimationFrame(tick); }
    pb.addEventListener("click", function(){ if(playing){ playing = false; render(); } else play(); });
    sp.addEventListener("click", function(){ speed = speed === 1 ? 2 : speed === 2 ? 4 : 1; sp.textContent = speed + "×"; });
    cv.addEventListener("click", function(e){ var r = cv.getBoundingClientRect(); cur = clamp(Math.floor((e.clientY - r.top) / r.height * rows) * cols + Math.floor((e.clientX - r.left) / r.width * cols) + 1, 0, N); render(); });
    cv.addEventListener("keydown", function(e){ if(e.key === "ArrowRight"){ cur = Math.min(N, cur + 1); render(); e.preventDefault(); } if(e.key === "ArrowLeft"){ cur = Math.max(0, cur - 1); render(); e.preventDefault(); } });
    root.querySelectorAll("[data-jump]").forEach(function(b){ b.addEventListener("click", function(){ playing = false; cur = +b.dataset.jump; render(); }); });
    size(); render();
    var auto = new IntersectionObserver(function(es){ if(es[0].isIntersecting && !cur && !RM.matches){ play(); auto.disconnect(); } }, {threshold:.45});
    auto.observe(root);
    var rt; addEventListener("resize", function(){ clearTimeout(rt); rt = setTimeout(function(){ size(); render(); }, 150); });
  }

  /* ---------- Forms: write the email in the visitor's own mail app, and show it if no app opens ---------- */
  function compose(f, to, subject, body){
    location.href = "mailto:" + to + "?subject=" + encodeURIComponent(subject) + "&body=" + encodeURIComponent(body);
    var box = f.parentNode.querySelector(".mailbox");
    if(!box){
      box = document.createElement("div"); box.className = "mailbox"; box.setAttribute("role", "status");
      box.innerHTML = '<p>Your email app should open with this message. If it does not, copy it and send it to <a></a>.</p><textarea readonly rows="7" aria-label="Your message"></textarea><button class="btn line sm" type="button">Copy message</button>';
      f.parentNode.insertBefore(box, f.nextSibling);
      box.querySelector("button").addEventListener("click", function(){
        var t = box.querySelector("textarea"), b = this; t.select();
        var ok = function(){ b.textContent = "Copied"; };
        if(navigator.clipboard) navigator.clipboard.writeText(t.value).then(ok, function(){ if(document.execCommand("copy")) ok(); });
        else if(document.execCommand("copy")) ok();
      });
    }
    var a = box.querySelector("a"); a.href = "mailto:" + to; a.textContent = to;
    box.querySelector("textarea").value = "Subject: " + subject + "\n\n" + body; box.querySelector("button").textContent = "Copy message";
  }
  function each(sel, fn){
    document.querySelectorAll(sel).forEach(function(f){
      f.addEventListener("submit", function(e){
        e.preventDefault(); var d = new FormData(f);
        fn(f, function(k){ return (d.get(k) || "").toString().trim(); }, (f.dataset.mail || f.getAttribute("action")).replace(/^mailto:/, ""));
      });
    });
  }
  each("form[data-capture]", function(f, g, to){
    if(g("email")) compose(f, to, "Partner with Scrumple: " + g("email"), "Hi Scrumple,\n\nPlease get in touch at " + g("email") + ".\n\nWe are working on: \n");
  });
  each("form[data-partner]", function(f, g, to){
    compose(f, to, "Partner with Scrumple: " + g("org"), "Name: " + g("first") + " " + g("last") + "\nWork email: " + g("email") + "\nOrganization: " + g("org") + "\nArea: " + (g("area") || "Not given") + "\n\n" + g("msg") + "\n");
  });
  each("form#cform", function(f, g, to){
    compose(f, to, "Scrumple: " + g("topic") + (g("company") ? " for " + g("company") : ""), g("msg") + "\n\n" + g("name") + "\n" + g("email") + (g("company") ? "\n" + g("company") : ""));
  });

  /* ---------- Product explainer: tabs that auto-advance while in view ---------- */
  document.querySelectorAll("[data-show]").forEach(function(sh){
    var tabs = [].slice.call(sh.querySelectorAll(".sh-tab")), T = 8000, timer = null, seen = false;
    var reduce = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
    sh.style.setProperty("--sh-t", T / 1000 + "s");
    function show(k){
      tabs.forEach(function(t){ var on = t.dataset.sh === k; t.classList.toggle("on", on); t.setAttribute("aria-selected", on); });
      sh.querySelectorAll(".sh-pane").forEach(function(p){
        var on = p.dataset.pane === k; p.hidden = !on; p.classList.toggle("on", on); p.classList.remove("play");
        if(on){ void p.offsetWidth; p.classList.add("play"); }
      });
    }
    function next(){ var i = tabs.findIndex(function(t){ return t.classList.contains("on"); }); show(tabs[(i + 1) % tabs.length].dataset.sh); }
    function run(){ clearInterval(timer); if(!reduce && !sh.classList.contains("paused")) timer = setInterval(next, T); }
    tabs.forEach(function(t){ t.addEventListener("click", function(){ sh.classList.add("paused"); clearInterval(timer); show(t.dataset.sh); }); });
    if("IntersectionObserver" in window){
      new IntersectionObserver(function(es){ es.forEach(function(e){
        if(e.isIntersecting){ if(!seen){ seen = true; show(tabs[0].dataset.sh); } run(); } else clearInterval(timer);
      }); }, {threshold: .35}).observe(sh);
    } else show(tabs[0].dataset.sh);
  });

  /* ---------- Price builder: show the picked option's description under its row ---------- */
  document.querySelectorAll("[data-build] form").forEach(function(f){
    function upd(){ f.querySelectorAll(".pick").forEach(function(fs){
      var d = fs.querySelector("[data-pd]"), c = fs.querySelector("input[type=radio]:checked");
      if(d) d.textContent = c && c.dataset.d ? c.dataset.d : "";
    }); }
    f.addEventListener("change", function(){ setTimeout(upd, 0); }); upd();
  });
})();
