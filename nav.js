/* nav.js: the top nav and small page behaviours, shared by every page.
 *
 * markup it expects:
 *   header.site-nav > .nav-in > a.logo, nav#nav.nav-links, a.nav-cta, button#nav-menu
 *   a.skip, first in the body, pointing at main
 *   any .reveal element fades and rises in once, when it scrolls into view
 *
 * the bar gains .scrolled (a hairline) once the page leaves the top. Under 900px the links fold
 * into a menu opened by button#nav-menu; Escape or a click outside closes it.
 */
(() => {
  "use strict";
  const root = document.documentElement;
  root.classList.add("js");
  const bar = document.querySelector(".site-nav"), nav = document.getElementById("nav"), btn = document.getElementById("nav-menu");

  /* ---------- the hairline under the bar once scrolled ---------- */
  if (bar) {
    let q = false;
    const mark = () => { q = false; bar.classList.toggle("scrolled", scrollY > 8); };
    addEventListener("scroll", () => { if (!q) { q = true; requestAnimationFrame(mark); } }, { passive: true });
    mark();
  }

  /* ---------- skip link: move focus into main, not just the scroll ---------- */
  const skip = document.querySelector("a.skip");
  if (skip) skip.addEventListener("click", () => {
    const m = document.getElementById(decodeURIComponent(skip.hash.slice(1)));
    if (m) { m.tabIndex = -1; m.focus({ preventScroll: true }); }
  });

  /* ---------- reveal on scroll ---------- */
  const els = [...document.querySelectorAll(".reveal")];
  if (els.length) {
    if (!("IntersectionObserver" in window) || matchMedia("(prefers-reduced-motion: reduce)").matches) els.forEach((e) => e.classList.add("in"));
    else {
      const io = new IntersectionObserver((es) => { for (const e of es) if (e.isIntersecting) { e.target.classList.add("in"); io.unobserve(e.target); } }, { rootMargin: "0px 0px -8% 0px", threshold: 0.08 });
      els.forEach((e) => io.observe(e));
    }
  }

  /* ---------- the narrow-screen menu ---------- */
  if (!bar || !nav || !btn) return;
  const isOpen = () => btn.getAttribute("aria-expanded") === "true";
  function set(open) { btn.setAttribute("aria-expanded", String(open)); bar.classList.toggle("open", open); btn.textContent = open ? "Close" : "Menu"; }
  btn.addEventListener("click", () => { set(!isOpen()); if (isOpen()) { const f = nav.querySelector("a"); if (f) f.focus({ preventScroll: true }); } });
  nav.addEventListener("click", (e) => { if (e.target.closest("a")) set(false); });
  addEventListener("keydown", (e) => { if (e.key === "Escape" && isOpen()) { set(false); btn.focus(); } });
  addEventListener("pointerdown", (e) => { if (isOpen() && !bar.contains(e.target)) set(false); });
  matchMedia("(min-width: 901px)").addEventListener("change", (m) => { if (m.matches) set(false); });
})();
