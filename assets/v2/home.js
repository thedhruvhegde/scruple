/* Home page: the portal player (explore, then email), the four-step walkthrough, reveals and schematic animations. */
(function(){
  "use strict";
  var RM = matchMedia("(prefers-reduced-motion: reduce)").matches;
  var px = document.querySelector("[data-portal]");
  if(px){
    var btn = px.querySelector("[data-open]"), form = px.querySelector("[data-pxform]"), mail = px.querySelector(".px-mail");
    var lab = btn.querySelector("[data-lab]"), arr = btn.querySelector("[data-arr]");
    btn.addEventListener("click", function(e){
      if(!px.classList.contains("open")){
        e.preventDefault();
        px.classList.add("open");
        setTimeout(function(){ px.classList.add("mail"); lab.textContent = "Keep me posted"; arr.textContent = "→"; mail.tabIndex = 0; btn.type = "submit"; }, RM ? 0 : 650);
        // after a moment, glide down a little so the whole ring of windows is in view
        setTimeout(function(){ if(scrollY < 30){ var r = px.querySelector(".px-stage").getBoundingClientRect(); var y = scrollY + r.top + r.height / 2 - innerHeight / 2 + 30; if(y > 0) scrollTo({top: y, behavior: RM ? "auto" : "smooth"}); } }, 1100);
        var v = px.querySelector("video"); if(v && v.paused){ var p = v.play(); if(p && p.catch) p.catch(function(){}); }
      }
    });
    // after opening, a first scroll glides to the walkthrough
    var glided = false;
    addEventListener("wheel", function(e){
      if(glided || !px.classList.contains("open") || e.deltaY <= 0 || scrollY > 40) return;
      glided = true; e.preventDefault();
      document.getElementById("happening").scrollIntoView({behavior: RM ? "auto" : "smooth"});
    }, {passive:false});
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
  var rv = new IntersectionObserver(function(es){ es.forEach(function(e){ if(e.isIntersecting){ e.target.classList.add("in"); rv.unobserve(e.target); } }); }, {rootMargin:"0px 0px -10% 0px"});
  document.querySelectorAll(".sx-h,.an-frame,.sw-g,.edge,.sv,.gz-win,.bc,.labx-h").forEach(function(el, i){ if(!RM){ el.setAttribute("data-reveal", ""); el.style.transitionDelay = (el.classList.contains("sv") || el.classList.contains("bc") ? (i % 3) * 0.09 : 0) + "s"; } rv.observe(el); });
  if(RM) document.querySelectorAll("svg.sk").forEach(function(s){ if(s.pauseAnimations) s.pauseAnimations(); });
})();
