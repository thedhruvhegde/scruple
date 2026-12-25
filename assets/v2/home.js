/* Home page: the portal player, the four-step walkthrough and the schematic animations. */
(function(){
  "use strict";
  var RM = matchMedia("(prefers-reduced-motion: reduce)").matches;
  var px = document.querySelector("[data-portal]");
  if(px){
    var btn = px.querySelector("[data-open]");
    btn.addEventListener("click", function(){
      if(px.classList.contains("open")){ document.getElementById("happening").scrollIntoView({behavior: RM ? "auto" : "smooth"}); return; }
      px.classList.add("open");
      btn.innerHTML = 'See how it works <span aria-hidden="true">↓</span>';
      var v = px.querySelector("video"); if(v && v.paused){ var p = v.play(); if(p && p.catch) p.catch(function(){}); }
    });
  }
  var steps = [].slice.call(document.querySelectorAll("[data-step]"));
  var figs = [].slice.call(document.querySelectorAll("[data-fig]"));
  var rail = [].slice.call(document.querySelectorAll(".sx-rail i"));
  function show(i){
    steps.forEach(function(s, k){ s.classList.toggle("on", k === i); });
    figs.forEach(function(f, k){ f.classList.toggle("on", k === i); });
    rail.forEach(function(r, k){ r.classList.toggle("on", k <= i); });
  }
  if(steps.length){
    show(0);
    var io = new IntersectionObserver(function(es){
      es.forEach(function(e){ if(e.isIntersecting) show(+e.target.getAttribute("data-step")); });
    }, {rootMargin: "-45% 0px -45% 0px"});
    steps.forEach(function(s){ io.observe(s); });
  }
  if(RM) document.querySelectorAll("svg.sk").forEach(function(s){ if(s.pauseAnimations) s.pauseAnimations(); });
})();
