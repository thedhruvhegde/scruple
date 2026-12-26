/* Scrumple: menus, copy buttons, email drafts, the step viewer and the grade example. Every page works without it. */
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

  /* key steps: all four are in the page; with scripts on, one shows at a time */
  all("[data-viewer]", function(v){
    var ev = [].slice.call(v.querySelectorAll(".ev")), tabs = [].slice.call(v.querySelectorAll(".vtabs a")), at = 0, say = v.querySelector("[data-say]");
    var prev = v.querySelector("[data-prev]"), next = v.querySelector("[data-next]");
    function show(i, speak){ at = i; ev.forEach(function(e, k){ e.hidden = k !== i; }); tabs.forEach(function(t, k){ if(k === i) t.setAttribute("aria-current", "step"); else t.removeAttribute("aria-current"); });
      prev.disabled = !i; next.disabled = i === ev.length - 1; if(speak) say.textContent = "Showing " + ev[i].querySelector("h3").textContent; }
    function hash(){ var i = ev.findIndex(function(e){ return "#" + e.id === location.hash; }); if(i >= 0){ show(i); return true; } }
    tabs.forEach(function(t, i){ t.addEventListener("click", function(e){ e.preventDefault(); history.replaceState(null, "", t.hash); show(i, true); }); });
    prev.addEventListener("click", function(){ show(at - 1, true); if(prev.disabled) next.focus(); }); next.addEventListener("click", function(){ show(at + 1, true); if(next.disabled) prev.focus(); });
    v.querySelector(".vnav").hidden = false;
    if(hash()) ev[at].scrollIntoView(); else show(0);
    addEventListener("hashchange", function(){ if(hash()) ev[at].scrollIntoView(); });
  });

  all("[data-grade]", function(g){
    var b = g.querySelector("[data-fail]"), h = g.querySelector('[data-h="5"]'), r = g.querySelector("[data-r]"), ok = h.innerHTML;
    b.hidden = false;
    b.addEventListener("click", function(){ var on = b.getAttribute("aria-pressed") !== "true"; b.setAttribute("aria-pressed", on); h.innerHTML = on ? '<span class="st no">Failed</span>' : ok; r.textContent = on ? "0.00" : "0.92"; });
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
})();
