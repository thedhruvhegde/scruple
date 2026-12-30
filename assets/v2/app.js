/* Scrumple: menus, copy buttons, email drafts, the sliding steps, the opening film and the grade example. Every page works without it. */
(function(){
  "use strict";
  var S = window.Scrumple = window.Scrumple || {}, d = document;
  S.rm = matchMedia("(prefers-reduced-motion: reduce)");
  S.esc = function(s){ return String(s).replace(/[&<>"]/g, function(c){ return {"&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;"}[c]; }); };
  S.money = function(m, cur){ var v = (Math.abs(m) / 100).toLocaleString("en-US", {minimumFractionDigits:2, maximumFractionDigits:2}); return (m < 0 ? "−" : "") + (!cur || cur === "USD" ? "$" : cur + " ") + v; };
  var cache = {};
  S.json = function(u){ return cache[u] || (cache[u] = fetch(u).then(function(r){ if(!r.ok) throw new Error(r.status); return r.json(); }).catch(function(e){ delete cache[u]; throw e; })); };
  function all(q, f, r){ [].forEach.call((r || d).querySelectorAll(q), f); }

  /* menus: Escape and an outside click close them, and focus goes back to the button */
  var menus = d.querySelectorAll(".drop,.menu");
  d.addEventListener("keydown", function(e){ if(e.key === "Escape") all(".drop[open],.menu[open]", function(m){ var inside = m.contains(d.activeElement); m.open = false; if(inside) m.querySelector("summary").focus(); }); });
  d.addEventListener("click", function(e){ [].forEach.call(menus, function(m){ if(m.open && !m.contains(e.target)) m.open = false; }); });
  d.addEventListener("focusin", function(e){ [].forEach.call(menus, function(m){ if(m.open && !m.contains(e.target)) m.open = false; }); });

  /* copy */
  function copy(b, text){
    var was = b.dataset.was || (b.dataset.was = b.textContent);
    function say(t){ b.textContent = t; setTimeout(function(){ b.textContent = was; }, 2000); }
    function old(){ var t = d.createElement("textarea"); t.value = text; d.body.appendChild(t); t.select(); var ok = d.execCommand("copy"); t.remove(); b.focus(); say(ok ? "Copied" : "Select and copy it"); }
    if(navigator.clipboard) navigator.clipboard.writeText(text).then(function(){ say("Copied"); }, old); else old();
  }
  all("[data-copy],[data-copy-link]", function(b){ b.hidden = false; b.setAttribute("aria-live", "polite"); b.addEventListener("click", function(){ copy(b, b.dataset.copy || location.origin + location.pathname + b.dataset.copyLink); }); });

  /* forms write an email draft; the text stays on the page in case no email app opens */
  all("form[data-mail]", function(f){
    f.addEventListener("submit", function(e){
      e.preventDefault();
      var g = function(k){ return ((f.elements[k] || {}).value || "").trim(); }, to = f.dataset.mail;
      var sub = "Scrumple: " + g("topic") + (g("company") ? " for " + g("company") : ""), body = g("msg") + "\n\n" + g("name") + "\n" + g("email") + (g("company") ? "\n" + g("company") : "");
      var box = f.nextElementSibling;
      if(!box || !box.classList.contains("mailbox")){
        box = d.createElement("div"); box.className = "mailbox"; box.setAttribute("role", "status");
        box.innerHTML = '<p>A draft should open in your email app. If it does not, copy this text and send it to <a href="mailto:' + to + '">' + to + '</a>.</p><textarea readonly rows="7" aria-label="Your message"></textarea><button class="btn sm" type="button">Copy message</button>';
        f.after(box); box.querySelector("button").addEventListener("click", function(){ copy(this, box.querySelector("textarea").value); });
      }
      box.querySelector("textarea").value = "Subject: " + sub + "\n\n" + body;
      location.href = "mailto:" + to + "?subject=" + encodeURIComponent(sub) + "&body=" + encodeURIComponent(body);
    });
  });

  /* key steps: all four are in the page. On a wide screen they slide past as you scroll; elsewhere they swipe. */
  all("[data-viewer]", function(v){
    var stage = v.querySelector(".vstage"), win = v.querySelector(".vwin"), track = v.querySelector(".vtrack"), ev = [].slice.call(v.querySelectorAll(".ev")), tabs = [].slice.call(v.querySelectorAll(".vtabs a")), say = v.querySelector("[data-say]");
    var last = ev.length - 1, pinned = false, at = -1, x = 0, raf = 0, step = 0, top = 0, fit = 0, wide = matchMedia("(min-width:1024px)");
    function mark(i){ if(i === at) return; at = i; tabs.forEach(function(t, k){ if(k === i) t.setAttribute("aria-current", "step"); else t.removeAttribute("aria-current"); }); }
    function smooth(p){ var i = Math.min(last, Math.floor(p)), f = p - i; f = Math.max(0, Math.min(1, (f - .3) / .55)); return Math.min(last, i + f * f * (3 - 2 * f)); }
    function goal(){ return Math.max(0, Math.min(last + .3, (scrollY - top) / step)); }
    function draw(){ raf = 0; if(!pinned) return; var p = goal(), t = smooth(p), d = t - x; x = Math.abs(d) < .0008 ? t : x + d * .2;
      track.style.transform = "translate3d(" + (-x * (ev[1].offsetLeft - ev[0].offsetLeft)) + "px,0,0)"; tabs.forEach(function(e, k){ e.style.setProperty("--p", Math.max(0, Math.min(1, p - k + (k === last ? .7 : 0))).toFixed(3)); }); mark(Math.round(x)); if(x !== t) raf = requestAnimationFrame(draw); }
    function tick(){ if(!raf) raf = requestAnimationFrame(draw); }
    function go(i, quick){ if(pinned) scrollTo({top:top + step * (i + (i ? .02 : 0)), behavior:quick || S.rm.matches ? "auto" : "smooth"}); else win.scrollTo({left:ev[i].offsetLeft - ev[0].offsetLeft, behavior:quick || S.rm.matches ? "auto" : "smooth"}); if(quick && pinned){ x = i; draw(); } }
    function height(){ if(!pinned && at >= 0) win.style.height = ev[at].offsetHeight + 24 + "px"; }
    function layout(){
      v.classList.add("on"); v.classList.remove("pin"); v.style.height = ""; track.style.transform = ""; win.style.height = "";
      v.classList.add("pin"); var h = stage.offsetHeight; pinned = wide.matches && !S.rm.matches && h + 24 <= innerHeight;
      if(pinned){ win.scrollLeft = 0; step = Math.round(innerHeight * .75); fit = Math.max(12, Math.min(96, (innerHeight - h) / 2)); stage.style.top = fit + "px"; v.style.height = h + step * (last + .3) + "px"; top = v.getBoundingClientRect().top + scrollY - fit; win.removeAttribute("tabindex"); x = smooth(goal()); draw(); }
      else { v.classList.remove("pin"); win.tabIndex = 0; mark(Math.max(0, at)); go(at, true); height(); }
    }
    function find(h){ return ev.findIndex(function(e){ return "#" + e.id === h; }); }
    function show(i, quick, talk){ if(!pinned){ v.scrollIntoView({behavior:quick || S.rm.matches ? "auto" : "smooth", block:"start"}); mark(i); height(); } go(i, quick); if(talk) say.textContent = "Showing " + ev[i].querySelector("h3").textContent; }
    d.addEventListener("click", function(e){ var a = e.target.closest && e.target.closest('a[href^="#step-"]'), i = a ? find(a.hash) : -1; if(i < 0) return; e.preventDefault(); history.replaceState(null, "", a.hash); if(!pinned && v.contains(a)){ go(i); say.textContent = "Showing " + ev[i].querySelector("h3").textContent; } else show(i, false, true); });
    win.addEventListener("focusin", function(e){ var i = ev.findIndex(function(n){ return n.contains(e.target); }); if(pinned && i >= 0 && i !== Math.round(smooth(goal()))) go(i, true); });
    var rest; win.addEventListener("scroll", function(){ if(pinned) return; mark(Math.max(0, Math.min(last, Math.round(win.scrollLeft / (ev[1].offsetLeft - ev[0].offsetLeft))))); clearTimeout(rest); rest = setTimeout(height, 120); }, {passive:true});
    addEventListener("scroll", function(){ if(pinned) tick(); }, {passive:true});
    var w = 0; function again(){ layout(); var i = find(location.hash); if(!w && i >= 0) show(i, true); w = innerWidth; }
    addEventListener("resize", function(){ if(innerWidth !== w || pinned || wide.matches) layout(); w = innerWidth; });
    new ResizeObserver(function(){ if(pinned) top = v.getBoundingClientRect().top + scrollY - fit; }).observe(d.body);
    addEventListener("hashchange", function(){ var i = find(location.hash); if(i >= 0) show(i, true); });
    (d.fonts && d.fonts.ready || Promise.resolve()).then(again);
  });

  /* the opening film: loads after the page, stops off screen, and has a pause button */
  all("[data-open]", function(o){
    var f = o.querySelector("video"), b = o.querySelector("[data-hold]"), on = !S.rm.matches && !(navigator.connection && navigator.connection.saveData), vis = true;
    if(!f) return;
    function set(){ o.classList.toggle("paused", !on); b.setAttribute("aria-pressed", String(!on)); if(on && vis){ if(!f.src) f.src = f.dataset.src; f.play().catch(function(){}); } else f.pause(); o.dispatchEvent(new Event("motion")); }
    if(S.rm.matches) return;
    b.hidden = false; b.addEventListener("click", function(){ on = !on; set(); });
    new IntersectionObserver(function(e){ vis = e[0].isIntersecting; set(); }).observe(o);
  });

  all("[data-grade]", function(g){
    var b = g.querySelector("[data-fail]"), h = g.querySelector('[data-h="5"]'), r = g.querySelector("[data-r]"), ok = h.innerHTML;
    b.hidden = false;
    b.addEventListener("click", function(){ var on = b.getAttribute("aria-pressed") !== "true"; b.setAttribute("aria-pressed", on); h.innerHTML = on ? '<span class="st no">Failed</span>' : ok; r.textContent = on ? "0.00" : "0.92"; });
  });

  /* the payment check on the lab page: every verdict is already in the page */
  all("[data-try]", function(t){
    var tabs = t.querySelectorAll("[data-case]"), panes = t.querySelectorAll("[data-pane]");
    t.querySelector("[data-cases]").hidden = false;
    tabs.forEach(function(b, i){ b.addEventListener("click", function(){
      tabs.forEach(function(x, j){ x.setAttribute("aria-pressed", j === i); });
      panes.forEach(function(p, j){ p.hidden = j !== i; });
    }); });
  });

  /* the replay and the app load only when asked for */
  function load(srcs){ return srcs.reduce(function(p, s){ return p.then(function(){ return new Promise(function(ok, no){ if(d.querySelector('script[src="' + s + '"]')) return ok(); var e = d.createElement("script"); e.src = s; e.onload = ok; e.onerror = function(){ e.remove(); no(new Error(s)); }; d.head.appendChild(e); }); }); }, Promise.resolve()); }
  all("[data-lx]", function(box){
    var btn = box.querySelector("button"), V = box.dataset.lx, q = box.dataset.v, hand = box.dataset.mode === "hand", keep = box.innerHTML;
    function start(){
      btn.disabled = true; btn.textContent = "Loading";
      load([V + "/ledgerline.js?v=" + q].concat(hand ? [] : [V + "/replay.js?v=" + q])).then(function(){
        return Promise.all([S.json(V + "/data/ledgerline_1000.json"), S.json(V + "/data/replay_gptoss_1000.json")]);
      }).then(function(r){
        var root = d.createElement("div"); root.className = "lx"; box.className = ""; box.replaceChildren(root);
        if(hand){ S.mountLedgerline(root, r[0]); root.querySelector("[data-x=view]").focus({preventScroll:true}); }
        else { var p = S.mountReplay(root, r[0], r[1]); root.querySelector("[data-x=play]").focus({preventScroll:true}); if(!S.rm.matches) p.play(); }
      }).catch(function(){
        box.className = "lx"; box.innerHTML = '<div class="lx-fail" role="alert"><p><b>The run did not load.</b> The case summary on this page is complete without it.</p><button class="btn" type="button">Try again</button></div>';
        btn = box.querySelector("button"); btn.addEventListener("click", start); btn.focus();
      });
    }
    btn.hidden = false; btn.addEventListener("click", start);
  });

  all(".chap a", function(a){ a.addEventListener("click", function(e){ var v = a.closest(".film").querySelector("video"); if(!v || !v.play) return; e.preventDefault(); var t = +a.dataset.t; function go(){ v.currentTime = t; v.play().catch(function(){}); } if(v.readyState) go(); else { v.addEventListener("loadedmetadata", go, {once:true}); v.load(); } }); });
  /* the card in a page's head leans toward the pointer */
  if(!S.rm.matches && matchMedia("(hover:hover)").matches) all("[data-tilt]", function(t){
    var c = t.firstElementChild, id = 0, x = 0, y = 0;
    function set(){ id = 0; c.style.setProperty("--ry", x * 14 + "deg"); c.style.setProperty("--rx", -y * 12 + "deg"); c.style.setProperty("--gx", 50 + x * 60 + "%"); }
    addEventListener("pointermove", function(e){ var r = t.getBoundingClientRect(); if(r.bottom < 0) return; x = Math.max(-1, Math.min(1, (e.clientX - r.left - r.width / 2) / (innerWidth / 2))); y = Math.max(-1, Math.min(1, (e.clientY - r.top - r.height / 2) / (innerHeight / 2))); if(!id) id = requestAnimationFrame(set); }, {passive:true});
  });
})();
