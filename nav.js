/* nav.js: the top bar and the light, shared by every page.
 *
 * markup it expects (stamped into each page by tools/site_chrome.py):
 *   header.bar
 *     nav#nav > ul.nav-main  the main menu; an item with a panel is li.dd > button.dd-btn[aria-controls] + div.dd-panel
 *     button#nav-menu        Menu, shown under 1100px; opens nav#nav as one dark sheet
 *     span.bar-rule > i      the bottom edge: i is the ====> fill of reading progress
 *   a.skip                   first in the body, href="#top" pointing at main; shown only on focus
 *
 * to add it to a page: link site.css, stamp the chrome, then
 *   <script src="nav.js" defer></script>   (or ../nav.js one level down)
 *
 * it only reads layout on scroll and flips attributes, so state changes instantly, no fades.
 * it also loads field.js, the fixed background (see the end of this file).
 */
(() => {
  "use strict";
  const bar = document.querySelector(".bar"), nav = document.getElementById("nav");
  if (!bar || !nav) return;

  /* ---------- the reading ruler ---------- */
  const rule = bar.querySelector(".bar-rule"), fill = rule && rule.querySelector("i");
  let queued = false, cw = 0, lastFill = -1;
  function measure() {
    if (!rule) return;
    const p = document.createElement("span");
    p.textContent = "0".repeat(40); p.style.cssText = "position:absolute;visibility:hidden";
    rule.appendChild(p); cw = p.getBoundingClientRect().width / 40; p.remove();
    lastFill = -1;
  }
  function mark() {
    queued = false;
    if (!fill || !cw) return;
    const max = document.documentElement.scrollHeight - innerHeight, p = max > 0 ? Math.min(1, Math.max(0, scrollY / max)) : 0;
    // whole characters only, so the ====> lands on the ruler's own grid
    const n = Math.max(0, Math.round(p * Math.floor(rule.clientWidth / cw)));
    if (n !== lastFill) { fill.style.width = (n * cw).toFixed(2) + "px"; lastFill = n; }
  }
  const queue = () => { if (!queued) { queued = true; requestAnimationFrame(mark); } };
  addEventListener("scroll", queue, { passive: true });
  addEventListener("resize", () => { measure(); queue(); });
  measure(); mark();
  if (document.fonts && document.fonts.ready) document.fonts.ready.then(() => { measure(); mark(); });

  /* ---------- skip link: move focus into main, not just the scroll ---------- */
  const skip = document.querySelector("a.skip");
  if (skip) skip.addEventListener("click", () => {
    const m = document.getElementById(decodeURIComponent(skip.hash.slice(1)));
    if (m) { m.tabIndex = -1; m.focus({ preventScroll: true }); }
  });

  /* ---------- the menus: one panel open at a time ----------
     A click toggles; on a fine pointer, hovering opens it too and leaving closes it after a
     short grace, so a diagonal move to the panel does not drop it. Escape closes and returns
     focus to the button; a click anywhere else closes. Under 1100px every group is open
     inside the Menu sheet, so the buttons do nothing there. */
  const wide = matchMedia("(min-width: 1100px)"), fine = matchMedia("(hover: hover) and (pointer: fine)");
  const dds = [...nav.querySelectorAll(".dd-btn")];
  const close = (except) => dds.forEach((b) => { if (b !== except) b.setAttribute("aria-expanded", "false"); });
  dds.forEach((b) => {
    const li = b.parentElement; let t = 0, hovered = -1e9;
    b.addEventListener("click", () => {
      if (!wide.matches) return;
      // a click that lands just after the hover opened the panel keeps it open
      const open = performance.now() - hovered < 600 || b.getAttribute("aria-expanded") !== "true";
      close(b); b.setAttribute("aria-expanded", String(open));
    });
    li.addEventListener("pointerenter", (e) => { if (e.pointerType !== "mouse" || !wide.matches || !fine.matches) return; clearTimeout(t); close(b); if (b.getAttribute("aria-expanded") !== "true") hovered = performance.now(); b.setAttribute("aria-expanded", "true"); });
    li.addEventListener("pointerleave", (e) => { if (e.pointerType !== "mouse" || !wide.matches) return; clearTimeout(t); t = setTimeout(() => b.setAttribute("aria-expanded", "false"), 180); });
    li.addEventListener("focusout", (e) => { if (wide.matches && !li.contains(e.relatedTarget)) b.setAttribute("aria-expanded", "false"); });
  });
  const syncNarrow = () => dds.forEach((b) => b.setAttribute("aria-expanded", wide.matches ? "false" : "true"));
  syncNarrow();

  /* ---------- the narrow-screen menu ---------- */
  const btn = document.getElementById("nav-menu");
  const isOpen = () => !!btn && btn.getAttribute("aria-expanded") === "true";
  function set(open) { if (!btn) return; btn.setAttribute("aria-expanded", String(open)); bar.classList.toggle("open", open); }
  if (btn) btn.addEventListener("click", () => { set(!isOpen()); if (isOpen()) { const f = nav.querySelector("a, button"); if (f) f.focus({ preventScroll: true }); } });
  nav.addEventListener("click", (e) => { if (e.target.closest("a")) { set(false); if (wide.matches) close(); } });
  addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    const open = dds.find((b) => wide.matches && b.getAttribute("aria-expanded") === "true");
    if (open) { close(); open.focus(); return; }
    if (isOpen()) { set(false); btn.focus(); }
  });
  addEventListener("pointerdown", (e) => { if (bar.contains(e.target)) return; if (isOpen()) set(false); if (wide.matches) close(); });
  wide.addEventListener("change", () => { set(false); syncNarrow(); });
})();

/* ---------- the background ----------
 * field.js draws the fixed field behind every page (the earth turning with the scroll, and faint
 * rows of ledger entries). It is loaded from beside this file, after the page is interactive, so it
 * never delays the first paint; with the same ?v= as this script, so both refresh together. */
(() => {
  const me = document.currentScript || document.querySelector('script[src*="nav.js"]');
  // the home page draws its own earth (earth.js) and opts out with <html data-field="off">
  if (!me || document.documentElement.classList.contains("theme-paper") || document.documentElement.dataset.field === "off") return;
  const u = new URL(me.src, location.href), src = u.href.replace(/nav\.js(\?.*)?$/, "field.js" + u.search);
  const add = () => { const s = document.createElement("script"); s.src = src; s.async = true; document.body.appendChild(s); };
  if ("requestIdleCallback" in window) requestIdleCallback(add, { timeout: 900 }); else setTimeout(add, 200);
})();
