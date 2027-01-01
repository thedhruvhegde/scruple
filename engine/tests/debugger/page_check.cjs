// Opens the debugger's page in a real browser and uses it as a person would.
// NODE_PATH=/opt/node-tools/node_modules node tests/debugger/page_check.cjs <url> <outdir> <url of a server with a saved run, and a live world nobody has used>
// The server must hold `live`, a run that paid a wrong account, and `run_1`, one whose payee has a
// hostile name, and `run_2`, one with the receipts of a guarded agent. Exit code 1 and a list if anything is wrong; one picture per view and width.
"use strict";
const { chromium } = require("playwright");
const [, , url, out, saved] = process.argv;
const wrong = [];
const check = (ok, text) => { if (!ok) { wrong.push(text); console.log(`WRONG: ${text}`); } };

/** Visible text with a contrast under 4.5 to 1. */
function faint() {
  const canvas = new OffscreenCanvas(1, 1).getContext("2d", { willReadFrequently: true });
  const rgb = (c) => { canvas.clearRect(0, 0, 1, 1); canvas.fillStyle = c; canvas.fillRect(0, 0, 1, 1); return [...canvas.getImageData(0, 0, 1, 1).data]; };
  const light = (c) => rgb(c).slice(0, 3).map((v) => v / 255).map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
    .reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
  const bad = new Set();
  for (const el of document.querySelectorAll("body *")) {
    if (!el.checkVisibility({ opacityProperty: true }) || ![...el.childNodes].some((n) => n.nodeType === 3 && n.data.trim())) continue;
    let under = el;
    while (under && rgb(getComputedStyle(under).backgroundColor)[3] === 0) under = under.parentElement;
    const [a, b] = [light(getComputedStyle(el).color), light(getComputedStyle(under || document.body).backgroundColor)].sort((x, y) => y - x);
    if ((a + 0.05) / (b + 0.05) < 4.5) bad.add(`${el.tagName}.${el.className} "${el.textContent.slice(0, 30)}"`);
  }
  return [...bad];
}

async function open(browser, width, height, scheme, address = url) {
  const page = await browser.newPage({ viewport: { width, height }, colorScheme: scheme });
  const origin = new URL(address).origin;
  page.on("console", (m) => { if (["error", "warning"].includes(m.type()) && !m.text().includes("401")) check(false, `console: ${m.text()}`); });
  page.on("pageerror", (e) => check(false, `script: ${e.message}`));
  page.on("request", (r) => check(r.url().startsWith(origin) || r.url().startsWith("blob:"), `asked for ${r.url()}`));
  // the page looks for news every 3 s. Nobody has to wait that long here
  await page.addInitScript(() => { const wait = setTimeout; window.setTimeout = (f, ms, ...a) => wait(f, ms === 3000 ? 200 : ms, ...a); });
  await page.goto(address);
  return page;
}
const ready = (page) => page.waitForSelector("#detail table");
const current = (page) => page.$eval(".step[aria-current]", (b) => Number(b.id.slice(5)));

async function looks(browser, width, height, scheme) {
  const page = await open(browser, width, height, scheme), at = `${width} ${scheme}`;
  await ready(page);
  const shot = async (name) => {
    await page.mouse.move(0, 0);
    await page.waitForTimeout(200);
    await page.screenshot({ path: `${out}/${width}-${scheme}-${name}.png`, fullPage: true });
    check(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `${at} ${name}: wider than the screen`);
    for (const f of await page.evaluate(faint)) check(false, `${at} ${name}: too faint: ${f}`);
    check(await page.isVisible(".sim"), `${at} ${name}: does not say simulated`);
  };
  await shot("run");
  const under = await page.evaluate(() => document.getElementById("detail").parentNode.tagName === "LI");
  check(under === width < 900, `${at}: the detail is in the wrong place`);
  await page.keyboard.press("w");
  await page.waitForSelector(".why");
  await page.keyboard.press("b");
  await page.waitForSelector("#branch");
  await shot("branch");
  await page.selectOption("#branch-do", "set");
  await shot("branch-set");
  await page.keyboard.press("Escape");
  await page.keyboard.press("c");
  await page.waitForSelector(".pairs");
  await shot("compare");
  await page.click("#run-run_1");
  await page.waitForFunction(() => document.getElementById("run-run_1").getAttribute("aria-current"));
  await ready(page);
  await shot("hostile");
  await page.close();
}

async function uses(browser) {
  const page = await open(browser, 1440, 900, "dark");
  await ready(page);
  check(!(await page.evaluate(() => location.href)).includes("sk_"), "the key stays in the address");
  await page.reload();
  await ready(page);

  // the run as it was: the mistake is chosen first, and says what the agent never opened
  const text = await page.innerText("main");
  for (const part of ["480.00 USD", "wrong account", "Never opened this", "UTC"]) check(text.includes(part), `no "${part}"`);
  const paid = await current(page);

  // keys
  await page.focus(`#step-${paid}`);
  for (const [key, want] of [["j", paid + 1], ["k", paid], ["ArrowDown", paid + 1], ["ArrowUp", paid], ["Home", 1], ["k", 1]]) {
    await page.keyboard.press(key);
    check(await current(page) === want, `${key} went to ${await current(page)}, not ${want}`);
  }
  await page.keyboard.press("?");
  check(await page.$eval("#help", (d) => d.open), "? opens no help");
  await page.keyboard.press("j");
  check(await current(page) === 1, "a key acts behind the help");
  await page.keyboard.press("Escape");
  await page.click(`#step-${paid}`);
  await ready(page);

  // the same payment to the account on record has no mistake
  await page.keyboard.press("b");
  await page.waitForSelector("#branch");
  const call = page.locator("#branch input").first();
  await call.focus();
  await page.keyboard.type("j");
  check(await current(page) === paid && (await call.inputValue()).endsWith("j"), "a letter typed in a field acts as a key");
  await call.fill("pay");
  const account = page.locator("#branch label", { hasText: /^account/ }).locator("input");
  const old = await account.inputValue();
  await account.fill("US9433821731");
  await page.click("#branch-go");
  await page.waitForSelector("#with-parent");
  check((await page.innerText("#wrong")).includes("No mistake"), "the branch still has a mistake");
  check((await page.innerText("#wrong")).includes("A real agent might have acted differently"), "the branch does not say what it is");
  check(await page.$eval("#run-live", (b) => b.textContent.includes("mistake")), "the live run changed");
  await page.click("#with-parent");
  await page.waitForSelector("#first");
  check((await page.innerText("#compare")).includes("They part here"), "no first difference");
  await page.keyboard.press("Escape");
  check(await page.isVisible("#work"), "Escape does not close the comparison");

  // a refused change is explained, and the form stays
  await page.click("#run-live");
  await page.waitForFunction(() => document.getElementById("run-live").getAttribute("aria-current"));
  await ready(page);
  await page.click("#do-branch");
  await page.locator("#branch label", { hasText: /^amount_minor/ }).locator("input").fill("4.80");
  await page.click("#branch-go");
  await page.waitForSelector("#bad:not(:empty)");
  check((await page.innerText("#bad")).includes("whole number"), "a wrong amount is not explained");
  check(await page.isVisible("#branch"), "the form is gone after a mistake");
  await page.keyboard.press("Escape");

  // saved and opened again, it is the same run
  const [file] = await Promise.all([page.waitForEvent("download"), page.click("#do-save")]);
  const before = await page.locator("#runs > li").count();
  await page.setInputFiles("#file", await file.path());
  await page.waitForFunction((n) => document.querySelectorAll("#runs > li").length > n, before);
  await ready(page);
  check((await page.innerText("#detail")).includes(old), "the saved run is another run");

  // dropped again, the live run is shown
  const kept = await page.locator("#runs > li").count();
  await page.click("#do-drop");
  await page.waitForFunction((n) => document.querySelectorAll("#runs > li").length < n, kept);
  check(await page.$eval("#run-live", (b) => b.getAttribute("aria-current")) === "true", "a dropped run is still shown");

  // the live run goes on while a person fills in the form: neither disturbs the other
  await ready(page);
  await page.keyboard.press("b");
  await page.waitForSelector("#branch");
  const field = page.locator("#branch input").first();
  await field.fill("half a wo");
  const steps = await page.locator(".step").count();
  const advance = async () => check((await fetch(new URL("/control/advance", url), {
    method: "POST", body: '{"hours": 1}', headers: { Authorization: `Bearer ${url.split("key=")[1]}` },
  })).ok, "the clock does not move");
  await advance();
  await page.waitForFunction((n) => document.querySelectorAll(".step").length > n, steps);
  await page.keyboard.type("rd");
  check(await field.inputValue() === "half a word", "the live run disturbs the form");
  await page.keyboard.press("Escape");

  // it goes on behind a comparison too, and is drawn when that is closed
  const drawn = (n) => page.waitForFunction((k) => document.querySelectorAll(".step").length > k, n, { timeout: 9000 })
    .catch(() => check(false, "the live run is out of date after a comparison"));
  const listed = (n) => page.waitForFunction((k) => parseInt(/(\d+) steps/.exec(document.getElementById("run-live").textContent)[1]) > k, n);
  let now = await page.locator(".step").count();
  await page.click("#do-compare");
  await page.waitForSelector("#first");
  await advance();
  await listed(now);
  await page.keyboard.press("Escape");
  await drawn(now);

  // a cause found for a shorter run is not shown for the longer one
  const go = async (id) => {
    await page.click(`#run-${id}`);
    await page.waitForFunction((x) => document.getElementById(`run-${x}`).getAttribute("aria-current"), id);
    await ready(page);
  };
  now = await page.locator(".step").count();
  await page.click("#why-0");
  await page.waitForSelector(".why");
  await go("run_1");
  await advance();
  await listed(now);
  await go("live");
  check(!(await page.locator(".why").count()), "an old cause is shown for a longer run");

  // a stop is told apart from the step it stands on, and a receipt is not called genuine
  await go("run_2");
  check((await page.innerText("#steps")).includes("Before this, Scrumple stopped a payment"), "a stop is not shown");
  await page.locator(".step", { has: page.locator(".v-stop") }).click();
  await page.waitForFunction(() => document.getElementById("detail").innerText.includes("480.00 USD to Oskell Supply. It was not made then"));
  check((await page.innerText("#detail")).includes("signature was not checked"), "a receipt looks genuine");

  // after a fact is changed by hand, the page says whose words the mistakes are in
  await go("live");
  await page.keyboard.press("b");
  await page.selectOption("#branch-do", "set");
  await page.click("#branch-go");
  await page.waitForSelector("#with-parent");
  check((await page.innerText("#wrong")).includes("A fact was changed by hand"), "no word about the changed fact");

  // hostile text is text
  await go("run_1");
  const seen = await page.evaluate(() => ({
    pwned: window.pwned, made: document.querySelectorAll("img, iframe, body script, [onerror]").length,
    turned: /[\u202A-\u202E\u2066-\u2069\u200B]/.test(document.body.textContent), named: document.body.innerText.includes("[U+202E]"),
  }));
  check(!seen.pwned && !seen.made, "a payee's name became HTML");
  check(!seen.turned && seen.named, "a character that turns text round is not shown");

  await page.click("#do-theme");
  check(await page.evaluate(() => getComputedStyle(document.documentElement).colorScheme) === "light", "the switch does nothing");
  await page.close();

  const shut = await open(browser, 390, 844, "light", url.split("#")[0]);
  check(await shut.isVisible("#ask") && !(await shut.isVisible("#main")), "no key, and no form that asks for it");
  await shut.fill("#key", "sk_control_wrong");
  await shut.keyboard.press("Enter");
  await shut.waitForSelector("#bad:not(:empty)");
  check(!(await shut.evaluate(() => sessionStorage.getItem("key"))), "a wrong key is kept");
  await shut.screenshot({ path: `${out}/390-light-key.png` });
  await shut.close();
}

/** `open run.json` shows that run, not the empty live world. */
async function opensSaved(browser) {
  const page = await open(browser, 1440, 900, "light", saved);
  await page.waitForSelector("#runs [aria-current]");
  check(await page.$eval("#runs [aria-current]", (b) => b.id) === "run-run_1", "a saved run is not shown first");
  await page.close();
}

(async () => {
  const browser = await chromium.launch();
  try {
    await uses(browser);
    await opensSaved(browser);
    // 768 has the layout of 390 and the colours of both, so one scheme is enough there
    for (const [width, height, ...schemes] of [[390, 844, "dark", "light"], [768, 1024, "light"], [1440, 900, "dark", "light"]]) {
      await Promise.all(schemes.map((scheme) => looks(browser, width, height, scheme)));
    }
  } finally { await browser.close(); }
  console.log(wrong.length ? `${wrong.length} wrong` : "The page is right at 390 and 1440, dark and light, and at 768, light.");
  process.exitCode = wrong.length ? 1 : 0;
})().catch((e) => { console.log(e.stack); process.exitCode = 1; });
