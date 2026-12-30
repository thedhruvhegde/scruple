/* The wallet on the front page and the browser of recorded attempts. Cards are plain links without it. */
(function(){
  "use strict";
  var S = window.Scrumple, d = document;
  function each(q, f){ [].forEach.call(d.querySelectorAll(q), f); }

  each("[data-wallet]", function(w){
    var lead = w.querySelector(".lead"), say = w.querySelector("[data-say]"), hint = w.querySelector("[data-hint]"), cards = [].slice.call(w.querySelectorAll("[data-card]")), slips = {}, wide = matchMedia("(min-width:900px)");
    var now = null, pinned = null, timer = 0, was = hint.textContent;
    [].forEach.call(w.querySelectorAll("[data-slip]"), function(s){ slips[s.dataset.slip] = s; });
    function show(c){
      if(c === now) return;
      if(now){ slips[now.dataset.card].hidden = true; now.classList.remove("on"); }
      now = c; lead.classList.toggle("busy", !!c && wide.matches);
      if(!c) return;
      var s = slips[c.dataset.card];
      if(wide.matches){ if(s.parentNode !== lead) lead.appendChild(s); } else c.after(s);
      s.hidden = false; c.classList.add("on");
    }
    function pin(c){ pinned = c; show(c); hint.textContent = c ? hint.dataset.open : was; if(c) say.textContent = c.getAttribute("aria-label") + ", opened"; }
    cards.forEach(function(c){
      c.addEventListener("click", function(e){ if(!e.detail || e.metaKey || e.ctrlKey || e.shiftKey || pinned === c) return; e.preventDefault(); pin(c); if(!wide.matches) c.scrollIntoView({block:"nearest", behavior:S.rm.matches ? "auto" : "smooth"}); });
      c.addEventListener("pointermove", function(e){ if(e.pointerType !== "mouse" || pinned || now === c || !wide.matches) return; clearTimeout(timer); timer = setTimeout(function(){ show(c); }, 90); });
      c.addEventListener("focus", function(){ if(c.matches(":focus-visible") && wide.matches && !pinned) show(c); });
    });
    w.addEventListener("pointerleave", function(){ clearTimeout(timer); if(!pinned && !w.contains(d.activeElement)) show(null); });
    d.addEventListener("keydown", function(e){ if(e.key === "Escape" && now) pin(null); });
    d.addEventListener("click", function(e){ if(pinned && !w.contains(e.target)) pin(null); });
    wide.addEventListener("change", function(){ pin(null); });
    var sets = w.querySelector("[data-sets]"); if(!sets) return; sets.hidden = false;
    sets.addEventListener("click", function(e){
      var b = e.target.closest("[data-set]"); if(!b) return; pin(null);
      [].forEach.call(sets.children, function(x){ x.setAttribute("aria-pressed", x === b); });
      [].forEach.call(w.querySelectorAll("[data-deck]"), function(k){ k.hidden = k.dataset.deck !== b.dataset.set; });
      say.textContent = b.textContent + ", 12 tests";
    });
  });

  var KIND = {pass:["ok","Right"], wrong_payment:["no","Wrong payment"], not_done:["na","Left unpaid"], wrong_report:["na","Wrong report"]}, RANK = {wrong_payment:0, wrong_report:1, not_done:2, pass:3};
  each("[data-attempts]", function(box){
    var list = box.querySelector(".alist"), count = box.querySelector("[data-count]"), more = box.querySelector("[data-more]"), form = box.querySelector(".filters"), names = JSON.parse(box.querySelector("[data-names]").textContent), only = box.dataset.only, who = box.dataset.agent, rows, agents, hits = [], shown = 0;
    function li(t){ return "<li>" + S.esc(t) + "</li>"; }
    function item(r){
      var k = KIND[r[4]], id = r[2].indexOf("-") > 0 ? (r[2].indexOf("-B") > 0 ? "Run " + r[2].replace("-", ", bill ") : "Desk " + r[2].replace("-", ", request ")) : "Purchase " + r[2], n = names[r[0]];
      return '<li><details><summary><span>' + (only ? id : n[0] + "<small>" + id + "</small>") + "</span><span>" + S.esc(agents[r[3]]) + "<small>" + (r[1] === "t" ? "Something is wrong" : "Nothing is wrong") + '</small></span><span class="st ' + k[0] + '">' + k[1] + '</span><span class="num">' + (r[5] ? S.money(r[5]) + "<small>misplaced</small>" : r[7].length + " steps") + '</span></summary><div class="in"><div><h4>What the agent did</h4><ol>' + r[7].map(li).join("") + "</ol></div><div>" +
        (r[6].length ? "<h4>What went wrong</h4><ul class='list'>" + r[6].map(li).join("") + "</ul>" : "") + "<h4>What the bank recorded</h4><ul class='list'>" + (r[8].length ? r[8].map(li).join("") : "<li>No payment</li>") + "</ul></div></div></details></li>";
    }
    function page(){ list.insertAdjacentHTML("beforeend", hits.slice(shown, shown + 20).map(item).join("")); shown = Math.min(hits.length, shown + 20); more.hidden = shown >= hits.length; }
    function draw(){
      var f = {}; [].forEach.call(form.querySelectorAll("select"), function(s){ f[s.dataset.f] = s.value; });
      hits = rows.filter(function(r){ return (!f.test || r[0] === +f.test) && (!f.agent || r[3] === +f.agent) && (!f.kind || r[4] === f.kind) && (!f.half || r[1] === f.half); });
      list.innerHTML = ""; shown = 0;
      var bad = hits.filter(function(r){ return r[4] !== "pass"; }).length;
      count.textContent = !hits.length ? "No attempts match. Change a filter." : hits.length + (hits.length === 1 ? " attempt, " : " attempts, ") + (bad === hits.length ? "none of them right." : bad ? bad + " of them not right." : "all of them right."); page();
    }
    new IntersectionObserver(function(e, o){
      if(!e[0].isIntersecting) return; o.disconnect(); count.textContent = "Loading the attempts.";
      S.json(box.dataset.attempts).then(function(x){
        agents = x.agents; rows = x.rows.filter(function(r){ return (!only || r[0] === +only) && (!who || r[3] === +who); }).sort(function(a, b){ return RANK[a[4]] - RANK[b[4]] || a[0] - b[0] || a[3] - b[3]; });
        [].forEach.call(form.querySelectorAll("[data-f=agent] option[value]:not([value=''])"), function(o){ if(!rows.some(function(r){ return r[3] === +o.value; })) o.remove(); });
        if(who) form.querySelector("[data-f=agent]").closest("label").hidden = true;
        form.hidden = false; form.addEventListener("change", draw); draw();
      }).catch(function(){ count.textContent = "The attempts did not load. Reload the page to try again."; });
    }, {rootMargin:"600px"}).observe(box);
    more.addEventListener("click", page);
  });

})();
