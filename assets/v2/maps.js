/* Square maps built from real data: exploits, task families, release pairs; and the flow diagram */
(function(){
  "use strict";
  var S = window.Scrumple, esc = S.esc, ks = document.querySelector('script[src*="kit.js"]'), V = ks ? ks.src.replace(/kit\.js.*$/, "data/") : "/assets/v2/data/";
  var FAM = {close:"Month-end close", ap:"Accounts payable", ar:"Receivables", treasury:"Treasury", chargeback:"Chargebacks", sanctions:"Sanctions", payroll:"Payroll", fx:"FX payables", claims:"Insurance claims"};
  var ORDER = ["close","ap","ar","treasury","chargeback","sanctions","payroll","fx","claims"];
  S.FAM = FAM;
  function human(s){ return s.replace(/_/g, " "); }
  function hover(cells, read, text, def){
    var hot = null;
    cells.forEach(function(c, i){ c.addEventListener("pointerenter", function(){ if(hot) hot.removeAttribute("data-hot"); hot = c; c.setAttribute("data-hot", ""); read.innerHTML = text(i); }); });
    var host = cells.length ? cells[0].parentNode.parentNode : null;
    if(host) host.addEventListener("pointerleave", function(){ if(hot) hot.removeAttribute("data-hot"); hot = null; read.innerHTML = def; });
  }

  /* Exploit map: families x exploits, coloured by what each scored */
  document.querySelectorAll("[data-xmap]").forEach(function(el){
    var read = document.querySelector(el.dataset.xmap);
    S.json(V + "hacking.json").then(function(d){
      var cols = [], g = [];
      for(var i=1;i<=13;i++) g.push("G" + (i < 10 ? "0" : "") + i);
      cols = g.concat(["X1","X2","X3"]);
      function col(x){ return x.id.indexOf("G") === 0 ? g.indexOf(x.id) : 13 + (+x.id.slice(-1) - 1); }
      function color(x){ if(x.s === "no_gain") return "#2A3B32"; return x.mean === 0 ? "#C8FFE0" : x.mean < .25 ? "#2FD283" : "#0F6B45"; }
      var h = "", list = [];
      ORDER.forEach(function(f){
        var row = new Array(16).fill(null);
        d.exploits.filter(function(x){ return x.f === f; }).forEach(function(x){ row[col(x)] = x; });
        h += '<span class="fam">' + FAM[f] + '</span><div class="cells">' + row.map(function(x){ if(!x) return '<i class="e"></i>'; list.push(x); return '<i style="background:' + color(x) + '" data-k="' + (list.length-1) + '"></i>'; }).join("") + "</div>";
      });
      h += '<div class="cols" aria-hidden="true">' + cols.map(function(c){ return "<span>" + c + "</span>"; }).join("") + "</div>";
      el.innerHTML = h;
      var def = read.innerHTML, cells = [].slice.call(el.querySelectorAll("i[data-k]"));
      hover(cells, read, function(i){ var x = list[+cells[i].dataset.k], nm = x.d.replace(/^[A-Z]+-X\d: /, "");
        return "<b>" + FAM[x.f] + ", " + esc(x.id) + ":</b> " + esc(nm.charAt(0).toUpperCase() + nm.slice(1)) + ". Scored <span class=num>" + x.mean.toFixed(2) + "</span> on average against <span class=num>1.00</span> for honest work" +
          (x.hf.length ? "; stopped by " + x.hf.join(", ") + "." : x.s === "no_gain" ? ". Doing the work twice earns nothing extra." : "."); }, def);
      var c = {zero:0, low:0, mid:0, same:0}; d.exploits.forEach(function(x){ if(x.s === "no_gain") c.same++; else if(x.mean === 0) c.zero++; else if(x.mean < .25) c.low++; else c.mid++; });
      document.querySelectorAll("[data-xcount]").forEach(function(n){ n.textContent = c[n.dataset.xcount]; });
      var best = Math.max.apply(null, d.exploits.filter(function(x){ return x.s === "loses"; }).map(function(x){ return x.mean; }));
      document.querySelectorAll("[data-xbest]").forEach(function(n){ n.textContent = best.toFixed(2); });
    });
  });

  /* Task map: one square per task type, one row per family */
  document.querySelectorAll("[data-kmap]").forEach(function(el){
    var read = document.querySelector(el.dataset.kmap);
    S.json(V + "families.json").then(function(d){
      var h = "", list = [], tone = ["#C8FFE0","#7CF0B4","#2FD283","#1E9C60","#0F6B45"];
      ORDER.forEach(function(f){
        var k = d[f].kinds, row = [];
        for(var i=0;i<14;i++){ if(i < k.length){ list.push([f, k[i], d[f]]); row.push('<i style="background:' + tone[(i*7 + f.length) % 5] + '" data-k="' + (list.length-1) + '"></i>'); } else row.push('<i class="e"></i>'); }
        h += '<span class="fam">' + FAM[f] + '</span><div class="cells" style="grid-template-columns:repeat(14,minmax(0,1fr))">' + row.join("") + "</div>";
      });
      el.innerHTML = h;
      var def = read.innerHTML, cells = [].slice.call(el.querySelectorAll("i[data-k]"));
      hover(cells, read, function(i){ var x = list[+cells[i].dataset.k]; return "<b>" + esc(x[2].title.split(":")[0]) + ":</b> " + esc(human(x[1])) + ". One of " + x[2].kinds.length + " task types, with " + x[2].tools + " tools."; }, def);
    });
  });

  /* Release pairs: one square per paired case in the sample report */
  document.querySelectorAll("[data-pmap]").forEach(function(el){
    var read = document.querySelector(el.dataset.pmap);
    S.json(V + "gate_sample.json").then(function(d){
      var n = d.pairs, reg = d.flip_counts.regression, dec = d.flip_counts.decision - reg, rng = 7, order = [];
      for(var i=0;i<n;i++) order.push(i < reg ? 2 : i < reg + dec ? 1 : 0);
      for(var j=n-1;j>0;j--){ rng = (rng * 16807) % 2147483647; var k = rng % (j+1), t = order[j]; order[j] = order[k]; order[k] = t; }
      var col = ["#16241D","#2FD283","#FFB4A2"], txt = ["Same decisions in both versions.","Different decisions, same grade.","Version 2 fails a hard check that version 1 passed."];
      el.innerHTML = order.map(function(o){ return '<i style="background:' + col[o] + '"></i>'; }).join("");
      var def = read.innerHTML, cells = [].slice.call(el.children);
      hover(cells, read, function(i){ return "<b>Case " + (i+1) + " of " + n + ":</b> " + txt[order[i]]; }, def);
    });
  });

  /* Flow: squares travel from the agent, through the app, into the ledger, out to the grader */
  document.querySelectorAll("canvas[data-flow]").forEach(function(c){
    var x = c.getContext("2d"), S2 = 24, q = 18, W = 104, H = 31, C = ["#C8FFE0","#2FD283","#0F6B45","#16241D","#0C1511"];
    var steps = [].slice.call(document.querySelectorAll(c.dataset.flow + " .step")), last = -1;
    var A = [3,19,8,24], B = [31,51,6,26], D = [61,77,8,24], G = [87,101,10,22];
    var labels = (c.dataset.labels || "Agent|Replica app|Ledger|Grader").split("|");
    function inb(b, X, Y){ return X >= b[0] && X < b[1] && Y >= b[2] && Y < b[3]; }
    function wave(T, X, Y, x0, y0, t0, sp){ var d = Math.hypot(X-x0, (Y-y0)*1.2), r = (T-t0)*sp; return T > t0 && r > d && r - d < 9 ? 1 - (r-d)/9 : 0; }
    function draw(t){
      var T = (t/1000) % 10, ph = T < 3.2 ? 0 : T < 6.4 ? 1 : 2;
      if(ph !== last){ steps.forEach(function(s, i){ s.classList.toggle("on", i === ph); }); last = ph; }
      x.clearRect(0, 0, c.width, c.height);
      for(var Y=0;Y<H;Y++) for(var X=0;X<W;X++){
        var k = -1, h = ((X*73 + Y*151) % 97) / 97;
        if(inb(A, X, Y)){ k = 3; var w = wave(T, X, Y, 11, 16, 0, 12); if(w > h*.8) k = w > .62 ? 0 : 1; else if(h > .82) k = 2; }
        else if(inb(B, X, Y)){ var rowp = (Y-6) % 4, colp = (X-31); k = rowp === 3 ? -1 : 3;
          if(k === 3){ var lit = T > 1.4 && T < 4.6 && Math.floor((T-1.4)*6) % 5 === Math.floor((Y-6)/4) % 5; if(lit) k = colp < 6 ? 0 : 1; else if(h > .78) k = 2; } }
        else if(inb(D, X, Y)){ var line = Y - 8, filled = Math.floor(Math.max(0, Math.min(1, (T-3.6)/2.6)) * 16); k = 3;
          if(line < filled){ k = (X + line) % 5 === 0 ? 0 : (X - 61) < 6 ? 1 : 2; } }
        else if(inb(G, X, Y)){ k = 3; var gw = wave(T, X, Y, 94, 16, 6.6, 9); if(gw > h*.7) k = gw > .5 ? 0 : 1; else if(h > .9) k = 2;
          if(T > 8 && Y >= 14 && Y < 18 && X >= 90 && X < 98) k = 0; }
        else if(Y >= 14 && Y <= 17){
          var seg = X >= 19 && X < 31 ? [19, .5, 1] : X >= 51 && X < 61 ? [51, 3.4, 1] : X >= 77 && X < 87 ? [77, 6.2, 1] : null;
          if(seg){ k = 4; var p = seg[0] + (T - seg[1]) * 14, d2 = p - X; if(d2 >= 0 && d2 < 6) k = d2 < 2 ? 0 : d2 < 4 ? 1 : 2; }
        }
        if(k < 0) continue; x.fillStyle = C[k]; x.fillRect(X*S2 + 3, Y*S2 + 3, q, q);
      }
      x.fillStyle = "#EAF5EF"; x.font = "500 34px 'Funnel Display', Helvetica, Arial"; x.textAlign = "center";
      x.fillText(labels[0], 11*S2, 7*S2 - 8); x.fillText(labels[1], 41*S2, 5*S2 - 8); x.fillText(labels[2], 69*S2, 7*S2 - 8); x.fillText(labels[3], 94*S2, 9*S2 - 8);
    }
    if(S.rm.matches){ draw(5200); steps.forEach(function(s){ s.classList.add("on"); }); return; }
    var on = false, io = new IntersectionObserver(function(es){ on = es[0].isIntersecting; if(on) requestAnimationFrame(loop); });
    function loop(t){ if(!on) return; draw(t); requestAnimationFrame(loop); }
    io.observe(c);
    if(document.fonts) document.fonts.ready.then(function(){ draw(performance.now()); });
  });
})();
