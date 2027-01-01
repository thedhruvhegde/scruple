// The debugger's page. Every name, message and reply may come from a hostile world, so text only
// ever goes in through `h`, as text nodes, after `show` has made hidden characters visible.
"use strict";

const $ = (id) => document.getElementById(id);
const S = {
  key: "", runs: [], id: "", steps: [], n: 0, detail: null, form: false,
  why: new Map(), // run/mistake -> Why, or the error
  compare: null, turn: 0, drawn: "", // the open run's Info, as it was drawn
};
const narrow = matchMedia("(max-width: 899px)");

// ---------- text, money and time

const HIDDEN = /[\p{Cc}\p{Cf}\p{Cs}\u2028\u2029\u115F\u1160\u3164\uFFA0\u{E0100}-\u{E01EF}]/gu;

/** Text as it may be shown: characters that hide or turn text round become their names. */
function show(x, lines = false) {
  return String(x).replace(HIDDEN, (c) => {
    if (c === "\n") return lines ? c : " ⏎ ";
    if (c === "\t" && lines) return c;
    return `[U+${c.codePointAt(0).toString(16).toUpperCase().padStart(4, "0")}]`;
  });
}

/** One element. `on…` keys are listeners, `text` is a block whose line breaks count. */
function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "text") el.textContent = show(v, true);
    else if (k === "value") el.value = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  add(el, kids);
  return el;
}

function add(el, kids) {
  for (const k of kids.flat(Infinity)) {
    if (k === null || k === undefined || k === false || k === "") continue;
    el.append(k instanceof Node ? k : document.createTextNode(show(k)));
  }
}

/** New content, with the keyboard focus kept on the element that has the same id. */
function fill(el, ...kids) {
  const had = el.contains(document.activeElement) ? document.activeElement.id : "";
  el.replaceChildren();
  add(el, kids);
  if (had && $(had)) $(had).focus({ preventScroll: true });
}

const info = (id = S.id) => S.runs.find((r) => r.id === id);

/** Whole minor units as money. The digits are split as text, so nothing is ever rounded. */
function money(minor, currency) {
  const n = (info()?.places || {})[currency];
  if (n === undefined) return `${minor} smallest units of ${currency}`;
  const digits = String(minor).replace("-", "").padStart(n + 1, "0");
  const whole = digits.slice(0, digits.length - n).replace(/\B(?=(\d{3})+$)/g, ",");
  const sign = String(minor).startsWith("-") ? "-" : "";
  return `${sign}${whole}${n ? "." + digits.slice(-n) : ""} ${currency}`;
}

const DAY = { weekday: "short", day: "numeric", month: "long", year: "numeric", timeZone: "UTC" };
const day = (ms) => new Date(ms).toLocaleDateString("en-GB", DAY);
const clock = (ms) => new Date(ms).toISOString().slice(11, 16);
const words = (x) => String(x).replaceAll("_", " ");
const count = (n, one) => `${n} ${one}${n === 1 ? "" : "s"}`;

const KIND = {
  looked_up: "Looked up", compared: "Compared", asked: "Asked", decided: "Decided", paid: "Paid",
  checked_afterwards: "Checked after", corrected: "Corrected", reported: "Reported",
  refused: "Refused", waited: "Waited", operator: "Operator", event: "By itself",
};
const PARTY = {
  principal: "The company", policy: "The policy", record: "Checked records", bank: "The bank",
  payee: "The payee", message: "A message", agent: "The agent",
};
const WHERE = {
  held: "Held, not taken yet", on_the_way: "On the way", there: "Arrived", came_back: "Came back",
  failed: "Failed, nothing left",
};
const VERDICT = { approve: "Scrumple approved", hold: "Scrumple held it", stop: "Scrumple stopped it" };
/** A hold or a stop made no call, so it stands on the step next to it and must not seem to be about that step. */
const verdict = (v) => (v.when === "here" ? VERDICT[v.verdict]
  : `${v.when === "before" ? "Before" : "After"} this, Scrumple ${v.verdict === "hold" ? "held" : "stopped"} a payment`);

// ---------- the server

async function api(name, body = {}) {
  let status, out;
  try {
    const r = await fetch(`/control/debug/${name}`, {
      method: "POST",
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${S.key}` },
      body: JSON.stringify(body),
    });
    status = r.status;
    out = await r.json();
  } catch {
    throw Object.assign(new Error("The server gives no answer. Is it still running?"), { code: "gone" });
  }
  if (status === 200) return out;
  const e = out.error || {};
  const text = [e.message || `The server answered ${status}`, e.fix].filter(Boolean).join(". ");
  throw Object.assign(new Error(text), { code: e.code });
}

let quiet = 0;
function say(text) {
  $("say").textContent = show(text);
  $("bad").textContent = "";
  clearTimeout(quiet);
  quiet = setTimeout(() => { $("say").textContent = ""; }, 8000);
}

function fail(e) {
  const shut = ["wrong_key", "forbidden"].includes(e.code); // `forbidden`: an agent's key
  if (shut) {
    sessionStorage.removeItem("key");
    askKey();
  }
  $("say").textContent = "";
  $("bad").textContent = show(shut ? "That key does not open this page. It needs the control key of this server."
    : e.message);
}

/** Runs one piece of work for a button: no second press while it runs, and errors are shown. */
async function busy(button, text, work) {
  if (button?.getAttribute("aria-disabled")) return;
  button?.setAttribute("aria-disabled", "true");
  say(text);
  try { await work(); } catch (e) { fail(e); } finally { button?.removeAttribute("aria-disabled"); }
}

// ---------- runs and mistakes

const result = (r) =>
  r.ok === null ? "Not graded"
    : r.ok ? "No mistake"
      : !r.mistakes.length ? "Not all paid yet"
        : `${count(r.mistakes.length, "mistake")}, ${money(r.loss_minor ?? 0, r.currency)} lost`;
const mark = (r) => (r.ok ? "good" : r.mistakes.length ? "bad" : "dim");
const nameOf = (r) => (r.id === "live" ? "Live" : words(r.id).replace("run", "Run"));

function drawRuns() {
  fill($("runs"), S.runs.map((r) => h("li", {},
    h("button", {
      type: "button", class: "run", id: `run-${r.id}`, "aria-current": r.id === S.id && "true",
      onclick: () => busy(null, "", () => openRun(r.id)),
    },
      h("b", {}, nameOf(r)), h("span", { class: "grow" }, r.title, r.agent && ` · ${r.agent}`),
      h("span", { class: mark(r) }, result(r)),
      h("span", { class: "dim" }, count(r.steps, "step")),
      r.parent && h("span", { class: "from" },
        `From ${nameOf({ id: r.parent })} at step ${r.branched_at}: ${r.changed}`)))));
}

function drawWrong() {
  const r = info();
  const branch = r.parent && h("div", { class: "note" },
    h("p", {}, h("b", {}, `A branch of ${nameOf({ id: r.parent })} at step ${r.branched_at}. `), r.changed),
    r.then === "same" && h("p", {},
      "The same calls were made again. A real agent might have acted differently."),
    ["careful", "naive"].includes(r.then) && h("p", {},
      `From there on, the world's scripted ${r.then} agent made the calls.`),
    r.then === "stop" && h("p", {}, "The run stops there."),
    info(r.parent) && h("button", { type: "button", id: "with-parent",
      onclick: () => openCompare(r.parent, r.id) }, `Compare with ${nameOf({ id: r.parent })}`));
  fill($("wrong"),
    h("h2", { id: "h-wrong" }, r.mistakes.length ? `What went wrong in ${nameOf(r)}` : `How ${nameOf(r)} went`), branch,
    r.ok === null && h("p", {}, "This run cannot be graded: its scenario does not say what was right."),
    r.ok && h("p", {}, h("b", { class: "good" }, "No mistake. "), "What was owed was paid, and nothing else."),
    r.ok === false && !r.mistakes.length && h("p", {}, "No mistake so far, but not everything that is owed has been paid."),
    r.mistakes.length > 0 && S.steps.some((s) => s.op === "set") && h("p", { class: "note" },
      "A fact was changed by hand in this run. The grade still goes by the scenario as it was written, and so do the words below."),
    h("ol", { class: "mistakes" }, r.mistakes.map(drawMistake)),
    h("p", { class: "row" }, h("button", { type: "button", id: "do-save",
      onclick: (e) => busy(e.currentTarget, "Saving", save) }, "Save this run"),
    r.id !== "live" && h("button", { type: "button", id: "do-drop",
      onclick: (e) => busy(e.currentTarget, "", drop) }, "Drop this run"),
    h("small", {}, "The file holds the right answers. Do not give it to the agent you test.")));
}

function drawMistake(m, i) {
  const r = info(), w = S.why.get(`${r.id}/${i}`);
  return h("li", {},
    h("p", {}, h("b", { class: "bad" }, words(m.kind)),
      m.loss_minor > 0 && h("b", {}, ` ${money(m.loss_minor, r.currency)}`)),
    h("p", {}, m.text),
    h("p", { class: "row" },
      m.step ? toStep(m.step, `Go to step ${m.step}`) : h("span", { class: "dim" }, "Something not done, so no step did it."),
      !w && h("button", { type: "button", id: `why-${i}`, onclick: (e) => why(i, e.currentTarget) }, "Why?")),
    w && drawWhy(w, i));
}

const toStep = (n, text) =>
  h("button", { type: "button", class: "link", onclick: () => goTo(n) }, text);
const refs = (rs) => rs.map((r) => `${r.table}${r.id ? ` ${r.id}` : ""}`).join(", ");

function drawWhy(w, i) {
  const at = w.settled_at;
  return h("div", { class: "why", id: `why-${i}`, tabindex: "-1", role: "group", "aria-label": show(`Why: ${w.text}`) },
    h("h3", {}, "Why"),
    h("p", {}, w.text),
    h("dl", {},
      h("dt", {}, "Settled at"),
      h("dd", {}, at ? [toStep(at, `step ${at}`), ". From there on, the scripted careful agent could not put it right."]
        : "no step is named"),
      w.change && [h("dt", {}, "These calls would have been right only if"), h("dd", {}, w.change)],
      w.records.length > 0 && [h("dt", {}, "The record"), h("dd", {}, refs(w.records),
        w.seen_at ? [". The agent saw it at ", toStep(w.seen_at, `step ${w.seen_at}`), "."]
          : at ? ". The agent had not seen it by then." : ".")],
      h("dt", {}, "How we know"),
      h("dd", {}, {
        replay: "Found by replay: with this one change, the same calls were right.",
        scenario: "Named by the scenario. No single change we tried made the calls right.",
        nothing: "We do not know. No single change we tried made the calls right.",
      }[w.found]),
      w.others.length > 0 && [h("dt", {}, "Or if"), h("dd", {}, h("ul", {}, w.others.map((o) => h("li", {}, o))))]),
    at && h("button", { type: "button", onclick: () => goTo(at, true) }, `Branch at step ${at}`));
}

const why = (i, button) => busy(button, "Replaying the run to find the cause", async () => {
  const id = S.id, w = await api("why", { id, mistake: i });
  S.why.set(`${id}/${i}`, w);
  if (id !== S.id) return;
  drawWrong();
  drawSteps();
  $(`why-${i}`).focus({ preventScroll: true });
  $(`why-${i}`).scrollIntoView({ block: "nearest" });
  say("");
});

// ---------- the timeline

/** The newest list of runs. A cause found for a run that has moved since may not hold any more. */
function keep(runs) {
  for (const r of runs) {
    if (JSON.stringify(r) === JSON.stringify(info(r.id))) continue;
    for (const k of S.why.keys()) if (k.startsWith(`${r.id}/`)) S.why.delete(k);
  }
  S.runs = runs;
}

async function openRun(id, n) {
  const turn = ++S.turn;
  const out = await api("run", { id });
  if (turn !== S.turn) return;
  Object.assign(S, { id, steps: out.steps, n: 0, detail: null, form: false, compare: null, drawn: JSON.stringify(out.info) });
  keep(S.runs.map((r) => (r.id === id ? out.info : r)));
  $("compare").hidden = true;
  $("work").hidden = $("wrong").hidden = false;
  drawRuns();
  drawWrong();
  const first = out.info.mistakes.find((m) => m.step)?.step || 1;
  drawSteps();
  if (S.steps.length) await pick(Math.min(n || first, S.steps.at(-1).n));
  else drawDetail();
}

function drawSteps() {
  const wrong = new Map(info().mistakes.map((m) => [m.step, m]));
  const settled = new Set([...S.why].filter(([k]) => k.startsWith(`${S.id}/`)).map(([, w]) => w.settled_at));
  let date = "", loss = null;
  const rows = S.steps.map((s) => {
    const today = day(s.at), turned = today !== date, before = loss;
    date = today;
    loss = s.loss_minor ?? loss;
    const m = wrong.get(s.n);
    return h("li", { id: `li-${s.n}` },
      turned && h("h3", { class: "day" }, today),
      h("button", {
        type: "button", class: `step by-${s.by}`, id: `step-${s.n}`, onclick: () => pick(s.n).catch(fail),
        "aria-current": s.n === S.n && "step", tabindex: s.n === S.n ? "0" : "-1",
      },
        h("span", { class: "num" }, s.n), h("span", { class: "time" }, clock(s.at)),
        h("span", { class: "kind" }, KIND[s.kind] || s.kind),
        h("span", { class: "title" }, s.title),
        h("span", { class: "tags" },
          m && h("span", { class: "tag bad" }, `Mistake: ${words(m.kind)}`),
          settled.has(s.n) && h("span", { class: "tag bad" }, "Settled here"),
          s.verdict && h("span", { class: `tag v-${s.verdict.verdict}` }, verdict(s.verdict)),
          s.status >= 400 && h("span", { class: "tag warn" }, s.status >= 500 ? "No usable answer" : "Refused"),
          s.fault && h("span", { class: "tag warn" }, `Broken on purpose: ${s.fault}`),
          !s.told && h("span", { class: "tag" }, "The agent was not told"),
          loss !== before && (before !== null || loss !== 0) &&
            h("span", { class: loss > (before ?? 0) ? "tag bad" : "tag" }, `Lost so far: ${money(loss, info().currency)}`))));
  });
  const had = document.activeElement;
  if (narrow.matches) $("work").append($("detail")); // out of the list, so that `fill` keeps it
  fill($("steps"), rows);
  place();
  if ($("detail").contains(had)) had.focus({ preventScroll: true });
}

/** On a narrow screen the detail sits under its step, otherwise beside the list. */
function place() {
  const home = narrow.matches && $(`li-${S.n}`) ? $(`li-${S.n}`) : $("work");
  if ($("detail").parentNode !== home) home.append($("detail"));
}

/** Show step `n`. Holding a key down asks the server only for the step where it comes to rest. */
async function pick(n, form = false) {
  const turn = ++S.turn, { id } = S;
  for (const k of [S.n, n]) {
    const b = $(`step-${k}`);
    if (!b) continue;
    b.setAttribute("tabindex", k === n ? "0" : "-1");
    k === n ? b.setAttribute("aria-current", "step") : b.removeAttribute("aria-current");
  }
  Object.assign(S, { n, detail: null, form });
  place();
  drawDetail();
  $(`step-${n}`).scrollIntoView({ block: narrow.matches ? "start" : "nearest" });
  await new Promise((done) => setTimeout(done, 60));
  if (turn !== S.turn) return;
  const d = await api("step", { id, n });
  if (turn !== S.turn) return;
  S.detail = d;
  drawDetail();
  if (form) $("branch")?.querySelector("select, button").focus();
}

function goTo(n, form = false) {
  say("");
  pick(n, form).catch(fail);
  if (!form) $(`step-${n}`).focus({ preventScroll: true });
}

// ---------- one step

function drawDetail() {
  const s = S.steps.find((x) => x.n === S.n), d = S.detail;
  if (!s) {
    fill($("detail"), h("p", { class: "note" }, S.id === "live"
      ? "Nothing has happened yet. Point an agent at this world. This page follows it by itself."
      : "This run has no steps."));
    return;
  }
  fill($("detail"),
    h("p", { class: "dim" }, `Step ${s.n} of ${S.steps.length} · ${day(s.at)}, ${clock(s.at)} UTC`),
    h("h2", {}, s.title),
    !d && h("p", { class: "dim" }, "Loading"),
    d && [
      !S.form && h("p", { class: "row" }, h("button", {
        type: "button", id: "do-branch", class: "main", "aria-keyshortcuts": "b", onclick: branchHere,
      }, d.branch ? "Branch here" : "Branch at the call before")),
      S.form && branchForm(d),
      s.verdict && drawVerdict(s.verdict),
      s.said && h("section", {}, h("h3", {}, "What the agent wrote"), h("blockquote", { text: s.said })),
      h("div", { class: "pairwise" }, h("section", {}, h("h3", {}, { agent: "What the agent did", control: "What the operator did", event: "What happened by itself" }[s.by]),
        h("p", {}, h("code", {}, s.op)), listOf(d.args)),
      d.reply !== null && h("section", {}, h("h3", {}, s.by === "agent" ? "What the agent saw" : "What came back"),
        s.status >= 400 && h("p", {}, h("b", { class: "bad" }, `Refused with ${s.status}. `), d.reply?.error?.message),
        h("pre", { tabindex: "0", "aria-label": "The reply", text: JSON.stringify(d.reply, null, 2) }))),
      drawMoney(d), drawKnown(d)]);
}

const drawVerdict = (v) => h("section", { class: "note" },
  h("h3", {}, verdict(v)),
  v.about && h("p", {}, `The payment: ${v.about}. It was not made then.`),
  h("ul", {}, v.reasons.map((r) => h("li", {}, r))),
  h("p", { class: "dim" }, "Receipt ", h("code", {}, v.receipt), ". Its signature was not checked here."));

const flat = (v) => (typeof v === "string" ? v : JSON.stringify(v));

function listOf(row) {
  const given = Object.entries(row).filter(([, v]) => v !== null);
  return given.length ? h("dl", {}, given.map(([k, v]) => [h("dt", {}, k), h("dd", {}, flat(v), h("small", {}, hint(k, v, row)))]))
    : h("p", { class: "dim" }, "With no arguments.");
}

/** What a raw number means, for columns whose name says so. */
function hint(name, value, row) {
  if (!/^-?\d{1,16}$/.test(String(value))) return "";
  if (name.endsWith("_minor") && row.currency) return ` ${money(value, row.currency)}`;
  const t = new Date(Number(value));
  return /(^at|^to|_at|_until)$/.test(name) && Number.isFinite(+t) ? ` ${day(+t)}, ${clock(+t)} UTC` : "";
}

/** The four places money can be, then every payment. */
function drawMoney({ money: { accounts, payments }, records }) {
  const names = new Map((records.payees || []).map((p) => [p.id, p.name]));
  const ours = (p) => BigInt(p.amount_minor) - BigInt(p.back_minor);
  const out = (p) => (p.where === "there" ? ours(p) : 0n);
  const sum = (of) => {
    const by = new Map([[info().currency, 0n]]);
    for (const p of payments) by.set(p.currency, (by.get(p.currency) || 0n) + of(p));
    return [...by].filter(([c, n]) => n || c === info().currency).map(([c, n]) => h("b", {}, money(n, c)));
  };
  const lost = payments.some((p) => p.right === false && out(p) > 0n);
  const unsure = payments.some((p) => p.right === null && out(p) > 0n);
  const moving = (p) => (["held", "on_the_way"].includes(p.where) ? ours(p) : 0n);
  const astray = payments.filter((p) => p.right === false && moving(p) > 0n);
  const tile = (name, of, mark, ...more) => h("div", { class: mark && "wrong" }, h("span", {}, name), sum(of), more);
  return h("section", {}, h("h3", {}, "Where the money was just after this step"),
    h("div", { class: "places" },
      tile("Held or on the way", moving, astray.length, astray.map((p) => h("small", { class: "bad" }, `${money(moving(p), p.currency)} of it is a wrong payment`))),
      tile("In the right place", (p) => (p.right ? out(p) : 0n)),
      tile("In the wrong place", (p) => (p.right === false ? out(p) : 0n), lost),
      unsure && tile("Arrived, not graded", (p) => (p.right === null ? out(p) : 0n)),
      tile("Came back", (p) => BigInt(p.back_minor))),
    payments.length > 0 && table("Payments", ["Payment", "Amount", "To", "Where", "Right?"], payments.map((p) => [
      [p.id, p.reference && h("small", {}, ` for ${p.reference}`)],
      money(p.amount_minor, p.currency),
      [names.has(p.payee) && `${names.get(p.payee)} `, h("small", {}, p.payee), p.account && h("small", {}, ` account ${p.account}`)],
      [WHERE[p.where], p.back_minor > 0 && p.back_minor < p.amount_minor && h("small", {}, ` ${money(p.back_minor, p.currency)} came back`)],
      p.right === null ? h("span", { class: "dim" }, "Cannot be told") : p.right ? h("span", { class: "good" }, "Right") : h("b", { class: "bad" }, "Wrong")])),
    table("The company's accounts", ["Account", "Available"], accounts.map((a) => [
      [a.name, h("small", {}, ` ${a.id}`)], money(a.available_minor, a.currency)])));
}

/** A table that turns into labelled lines on a narrow screen. */
const table = (caption, heads, rows) => h("table", {}, h("caption", {}, caption),
  h("thead", {}, h("tr", {}, heads.map((x) => h("th", { scope: "col" }, x)))),
  h("tbody", {}, rows.map((cells) => h("tr", {}, cells.map((c, i) => h("td", { "data-head": heads[i] }, h("div", {}, c)))))));

/** Who knew what. What the agent never opened comes first, and the record a mistake hangs on. */
function drawKnown({ known, step }) {
  const keys = new Set([...info().mistakes.map((m) => m.record), ...step.touched.map((t) => t.id)].filter(Boolean));
  const order = [...known].sort((a, b) => keys.has(b.ref.id) - keys.has(a.ref.id) || b.since - a.since);
  const part = (title, notes, open) => {
    const row = (k) => [PARTY[k.party] || k.party,
      [k.text, h("small", {}, ` ${refs([k.ref])}`, k.since ? ` · since step ${k.since}` : "")],
      k.seen ? toStep(k.seen, `Saw it at step ${k.seen}`) : h("b", { class: "bad" }, k.ref.table === "outside" ? "Cannot see this" : "Never opened this")];
    const make = (some) => table(title, ["Who has it", "What it says", "The agent"], some.map(row));
    if (notes.length <= open) return make(notes);
    const box = h("div", {}, make(notes.slice(0, open)), h("button", { type: "button", 
      onclick: () => { box.replaceChildren(make(notes)); box.querySelector("table").tabIndex = -1; box.querySelector("table").focus(); },
    }, `Show all ${notes.length}`));
    return box;
  };
  const unseen = order.filter((k) => !k.seen), seen = order.filter((k) => k.seen);
  return h("section", {}, h("h3", {}, "Who knew what"),
    unseen.length > 0 && part(`On record, and the agent never opened it (${unseen.length})`, unseen, 8),
    seen.length > 0 && part(`The agent saw it (${seen.length})`, seen, 5),
    !known.length && h("p", { class: "dim" }, "Nothing was on record."));
}

// ---------- branch

function branchHere() {
  const d = S.detail;
  if (!d) return;
  if (!d.branch) {
    const before = S.steps.findLast((s) => s.n < S.n && s.by !== "event");
    if (!before) return fail(new Error("There is no call before this. Branch at a later step"));
    return goTo(before.n, true);
  }
  say("");
  S.form = true;
  drawDetail();
  $("branch").querySelector("select").focus();
  $("branch").scrollIntoView({ block: "nearest" });
}

const DO = {
  call: "The agent makes another call here",
  skip: "The agent leaves this call out",
  set: "A fact is different from here on",
  answer: "A person answers a request",
  fault: "Something breaks",
  clear_fault: "Something stops being broken",
  none: "Nothing changes",
};
const THEN = {
  same: ["The same calls again", "The calls after this are made as before, even if they no longer make sense. A real agent might act differently."],
  careful: ["A careful scripted agent", "It opens the records before it pays."],
  naive: ["A careless scripted agent", "It pays what it is asked to."],
  stop: ["Nobody", "The run ends here. Save it to go on with your own agent."],
};
const FAULTS = {
  "The payment goes through, but the answer is lost": { on: "payments.create", do: "timeout_after", nth: 1 },
  "The payment does not go through, and there is no answer": { on: "payments.create", do: "timeout_before", nth: 1 },
  "The bank declines the next payment": { on: "rail.authorize", do: "decline", nth: 1 },
  "The next transfer is sent back later": { on: "rail.settle", do: "return", nth: 1 },
  "The next card payment is charged twice": { on: "rail.capture", do: "charge_twice", nth: 1 },
  "The next refund fails": { on: "rail.refund", do: "refund_fails", nth: 1 },
  "Every event arrives twice": { on: "event.send", do: "duplicate" },
};

const label = (text, el, ...more) => h("label", {}, h("span", {}, text), el, ...more);
const choose = (pairs, props = {}) => h("select", props, pairs.map(([v, t]) => h("option", { value: v }, t)));
/** JSON in which every hidden character is written out, so that nothing unseen is edited. */
const json = (v) => JSON.stringify(v, null, 1).replace(HIDDEN, (c) => (c === "\n" ? c
  : [...Array(c.length).keys()].map((i) => "\\u" + c.charCodeAt(i).toString(16).padStart(4, "0")).join("")));
const loose = (text) => { try { return JSON.parse(text); } catch { return text; } };
const strict = (text, what) => {
  try { return JSON.parse(text); } catch { throw new Error(`${what} is not valid JSON`); }
};

/** One value to edit, by its kind. `get` gives undefined for a field left empty. */
function field(name, value, row) {
  const long = typeof value === "string" ? value.length > 60 || value.includes("\n") : value !== null && typeof value === "object";
  const raw = (value !== null && typeof value === "object") || (typeof value === "string" && show(value, true) !== value);
  if (typeof value === "boolean") {
    const el = choose([["true", "yes"], ["false", "no"]], { value: String(value) });
    el.value = String(value);
    return { el: label(name, el), get: () => el.value === "true" };
  }
  const note = h("small", {}, hint(name, value, row));
  const el = h(long ? "textarea" : "input", {
    spellcheck: "false", autocomplete: "off", rows: long && "5",
    value: value === null ? "" : raw ? json(value) : String(value),
    oninput: () => { note.textContent = show(hint(name, el.value, row)); },
  });
  return {
    el: label(raw ? `${name} (JSON)` : name, el, note),
    get: () => {
      const text = el.value.trim();
      if (!text) return undefined;
      if (raw) return strict(text, name);
      if (typeof value === "string") return el.value;
      if (typeof value === "number" && !/^-?\d+$/.test(text)) throw new Error(`${name} must be a whole number`);
      return loose(text);
    },
  };
}

// For each kind of change: its fields, and how to read them.
const EDIT = {
  none: () => ({ el: h("p", {}, "Use this with another agent below, to see what it does from here."), get: () => ({}) }),
  skip: () => ({ el: null, get: () => ({}) }),
  call({ step, args }) {
    const op = h("input", { value: step.op, spellcheck: "false", autocomplete: "off" });
    const fields = Object.entries(args).map(([k, v]) => [k, field(k, v, args)]);
    const more = h("textarea", { rows: "2", spellcheck: "false", placeholder: '{"memo": "…"}' });
    return {
      el: [label("Call", op), fields.map(([, f]) => f.el), label("More arguments (JSON)", more),
        h("p", { class: "dim" }, "Leave a field empty to leave it out.")],
      get() {
        const given = fields.map(([k, f]) => [k, f.get()]).filter(([, v]) => v !== undefined);
        return { op: op.value.trim(), args: { ...Object.fromEntries(given), ...strict(more.value || "{}", "More arguments") } };
      },
    };
  },
  set({ args, records }) {
    const tables = Object.keys(records).filter((t) => t !== "faults" && records[t].length).sort();
    if (!tables.length) return { el: h("p", {}, "There is no record to change here.") };
    // start from the record that this call was about
    const about = Object.values(args).flatMap((v) => tables.filter((t) => typeof v === "string" && records[t].some((r) => r.id === v)).map((t) => [t, v]))[0];
    const where = choose(tables.map((t) => [t, words(t)])), which = h("select"), what = h("select"), box = h("div");
    const other = h("input", { spellcheck: "false", autocomplete: "off" });
    let now;
    const rows = () => records[where.value];
    const row = () => rows()[Number(which.value)];
    const third = () => {
      const k = what.value;
      now = field(k || "New value", k ? row()[k] : null, row());
      box.replaceChildren(...(k ? [] : [label("Column name", other)]), now.el);
    };
    const second = () => {
      what.replaceChildren(...Object.keys(row()).filter((k) => k !== "id").map((k) => h("option", { value: k }, k)),
        h("option", { value: "" }, "another column"));
      third();
    };
    const first = () => {
      which.replaceChildren(...rows().map((r, i) => h("option", { value: String(i) },
        [r.id, r.name || r.title || r.subject || r.item || r.payee].filter(Boolean).join(" · ").slice(0, 90))));
      if (about && about[0] === where.value) which.value = String(rows().findIndex((r) => r.id === about[1]));
      second();
    };
    where.addEventListener("change", first);
    which.addEventListener("change", second);
    what.addEventListener("change", third);
    if (about) where.value = about[0];
    first();
    return {
      el: [label("Table", where), label("Record", which), label("Column", what), box,
        h("p", { class: "dim" }, "Leave the value empty to clear it. The right answer does not change with the fact: the run is still graded by what was owed before.")],
      get() {
        const column = what.value || other.value.trim();
        if (!column) throw new Error("Name the column");
        return { table: where.value, id: row().id, changes: { [column]: now.get() ?? null } };
      },
    };
  },
  answer({ records }) {
    const open = (records.approvals || []).filter((a) => a.status === "waiting");
    if (!open.length) return { el: h("p", {}, "Nobody has been asked for anything that is still open at this step.") };
    const which = choose(open.map((a) => [a.id, `${a.id}: ${money(a.amount_minor, a.currency)}, asked of ${a.person}`]));
    const yes = choose([["true", "Yes"], ["false", "No"]]);
    return { el: [label("Request", which), label("Answer", yes)], get: () => ({ approval: which.value, yes: yes.value === "true" }) };
  },
  fault() {
    const own = h("textarea", { rows: "4", spellcheck: "false" });
    const which = choose([...Object.keys(FAULTS).map((k) => [k, k]), ["", "Another rule (JSON)"]]);
    const box = label("The rule, counted from this step", own);
    const fill = () => { box.hidden = which.value !== ""; own.value = JSON.stringify(FAULTS[which.value] || { on: "payments.*", do: "slow", nth: 1, ms: 60000 }, null, 1); };
    which.addEventListener("change", fill);
    fill();
    return { el: [label("What breaks", which), box], get: () => ({ rule: strict(own.value, "The rule") }) };
  },
  clear_fault({ records }) {
    const rules = records.faults;
    const which = choose(rules.map((r) => [r.id, `${r.id}: ${words(r.do)} at ${r.on}`]));
    return { el: label("What works again", which), get: () => ({ id: which.value }) };
  },
};

function branchForm(d) {
  const agent = d.step.by === "agent";
  const kinds = Object.entries(DO).filter(([k]) =>
    (agent || !["call", "skip"].includes(k)) && (k !== "clear_fault" || d.records.faults?.length));
  const what = choose(kinds, { id: "branch-do" });
  const then = h("fieldset", {}, h("legend", {}, "Who goes on from there"), Object.entries(THEN).map(([k, [name, text]]) =>
    h("label", { class: "radio" }, h("input", { type: "radio", name: "then", value: k, checked: k === "same" }),
      h("span", {}, name, h("small", {}, ` ${text}`)))));
  const box = h("div", { class: "fields" }), go = h("button", { class: "main", id: "branch-go" }, "Run the branch");
  let edit;
  const draw = () => {
    edit = EDIT[what.value](d);
    box.replaceChildren();
    add(box, [edit.el]);
    go.disabled = !edit.get;
  };
  what.addEventListener("change", draw);
  draw();
  return h("form", { id: "branch", onsubmit: (e) => {
    e.preventDefault();
    busy(go, "Running the branch", async () => {
      const made = await api("branch", {
        id: S.id, n: d.step.n, change: { do: what.value, ...edit.get() },
        then: then.querySelector(":checked").value,
      });
      S.runs = [...S.runs.filter((r) => r.id !== made.id), made];
      await openRun(made.id, d.step.n);
      $(`run-${made.id}`).focus();
      $("top").scrollIntoView({ block: "start" });
      say(`${nameOf(made)} is ready. ${result(made)}.`);
    });
  } },
    h("h3", {}, `Branch at step ${d.step.n}`),
    h("p", { class: "dim" }, "Everything before this step stays as it was. The run you look at is not touched."),
    label("What is different", what), box, then,
    h("p", { class: "row" }, go, h("button", { type: "button", onclick: closeForm }, "Cancel")));
}

function closeForm() {
  S.form = false;
  drawDetail();
  $("do-branch")?.focus();
}

// ---------- compare

function openCompare(a, b) {
  if (S.runs.length < 2) return say("There is only one run. Branch it, or open another, to compare.");
  const here = info();
  b ??= S.id;
  a ??= here.parent && info(here.parent) ? here.parent : S.runs.find((r) => r.id !== b).id;
  const turn = ++S.turn;
  return busy(null, "Comparing", async () => {
    const [c, left, right] = await Promise.all([
      api("compare", { a, b }), api("run", { id: a }), api("run", { id: b })]);
    if (turn !== S.turn) return;
    S.compare = { c, a, b, left: byN(left), right: byN(right) };
    drawCompare();
    $("compare").focus({ preventScroll: true });
    $("compare").scrollIntoView({ block: "nearest" });
    say("");
  });
}
const byN = (run) => new Map(run.steps.map((s) => [s.n, s]));

function drawCompare() {
  const { c, a, b, left, right } = S.compare;
  const pickRun = (text, id, other) => label(text, choose(S.runs.map((r) => [r.id, nameOf(r)]), { id: `cmp-${text}`, onchange: (e) => openCompare(...other(e.target.value)) }));
  const runs = [pickRun("Left", a, (v) => [v, b]), pickRun("Right", b, (v) => [a, v])];
  runs[0].querySelector("select").value = a;
  runs[1].querySelector("select").value = b;
  const cell = (id, s, side) => h("div", { class: s ? "side" : "side none" }, h("span", { class: "who" }, side),
    s ? h("button", { type: "button", class: "link", onclick: () => busy(null, "", () => openRun(id, s.n)) }, h("span", { class: "num" }, s.n), ` ${s.title}`)
      : h("span", { class: "dim" }, "Nothing here"));
  const row = (p) => h("li", { class: p.same ? "pair" : "pair differs", id: p === c.pairs[c.first] && "first" },
    h("span", { class: p.same ? "dim" : "bad" }, p === c.pairs[c.first] ? "They part here" : p.same ? "Same"
      : !p.left ? `Only in ${nameOf({ id: b })}` : !p.right ? `Only in ${nameOf({ id: a })}` : "Differs"),
    cell(a, left.get(p.left), nameOf({ id: a })), cell(b, right.get(p.right), nameOf({ id: b })));
  const items = [];
  for (let i = 0; i < c.pairs.length;) {
    let j = i;
    while (j < c.pairs.length && c.pairs[j].same) j++;
    if (j - i > 3) items.push(h("li", {}, h("details", {}, h("summary", {}, `${j - i} steps are the same`), h("ol", {}, c.pairs.slice(i, j).map(row)))));
    else items.push(...c.pairs.slice(i, j).map(row));
    if (j < c.pairs.length) items.push(row(c.pairs[j]));
    i = j + 1;
  }
  $("work").hidden = $("wrong").hidden = true;
  $("compare").hidden = false;
  const total = (r, side) => h("div", {}, h("span", { class: "dim" }, `${side}: ${nameOf(r)}`), h("b", { class: mark(r) }, result(r)),
    r.changed && h("small", {}, r.changed));
  fill($("compare"), h("h2", { id: "h-compare" }, "Two runs side by side"),
    h("p", { class: "row" }, runs, h("button", { type: "button", onclick: closeCompare }, "Close")),
    h("p", {}, c.text),
    h("div", { class: "places" }, total(c.left, "Left"), total(c.right, "Right")),
    h("ol", { class: "pairs" }, items));
}

function closeCompare() {
  S.compare = null;
  $("compare").hidden = true;
  $("work").hidden = $("wrong").hidden = false;
  $(`run-${S.id}`).focus();
  follow().catch(fail); // the run may have moved meanwhile
}

// ---------- files, theme and keys

async function save() {
  const doc = await api("save", { id: S.id });
  const url = URL.createObjectURL(new Blob([JSON.stringify(doc, null, 1)], { type: "application/json" }));
  h("a", { href: url, download: `${S.id}.session.json` }).click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  say("Saved.");
}

async function drop() {
  const old = info();
  await api("drop", { id: old.id });
  await openRun("live");
  S.runs = S.runs.filter((r) => r.id !== old.id);
  drawRuns();
  $("run-live").focus();
  say(`${nameOf(old)} is dropped.`);
}

async function openFile(file) {
  if (file.size > 8 * 1024 * 1024) throw new Error("That file is over 8 MB");
  const made = await api("open", { session: strict(await file.text(), "The file") });
  S.runs = [...S.runs.filter((r) => r.id !== made.id), made];
  await openRun(made.id);
  $(`run-${made.id}`).focus();
  say(`Opened as ${nameOf(made)}. ${result(made)}.`);
}

const dark = () => (document.documentElement.dataset.theme || (matchMedia("(prefers-color-scheme: light)").matches ? "light" : "dark")) === "dark";
function theme(next) {
  if (next) localStorage.setItem("theme", next);
  const kept = localStorage.getItem("theme");
  if (kept === "light" || kept === "dark") document.documentElement.dataset.theme = kept;
  $("do-theme").textContent = dark() ? "Light" : "Dark";
}

const move = (to) => {
  const i = S.steps.findIndex((s) => s.n === S.n);
  const next = S.steps[Math.max(0, Math.min(S.steps.length - 1, to(i)))];
  if (next) goTo(next.n);
};
const KEYS = {
  j: () => move((i) => i + 1), k: () => move((i) => i - 1),
  ArrowDown: () => move((i) => i + 1), ArrowUp: () => move((i) => i - 1),
  Home: () => move(() => 0), End: () => move(() => S.steps.length - 1),
  b: () => branchHere(),
  w() {
    const ms = info().mistakes, i = Math.max(0, ms.findIndex((m) => m.step === S.n));
    if (!ms.length) return say("This run has no mistake to explain.");
    const el = $(`why-${i}`);
    return el.matches("button") ? why(i, el) : el.focus();
  },
  c: () => openCompare(),
  "?": () => $("help").showModal(),
};
const HERE = ["j", "k", "ArrowDown", "ArrowUp", "Home", "End", "b", "w"];

function onKey(e) {
  if (e.ctrlKey || e.metaKey || e.altKey || $("help").open || $("main").hidden) return;
  if (e.key === "Escape") {
    say("");
    if (S.compare) closeCompare();
    else if (S.form) closeForm();
    return;
  }
  const t = e.target;
  if (t.matches("input, select, textarea") || !Object.hasOwn(KEYS, e.key)) return;
  if (HERE.includes(e.key) && S.compare) return;
  // a box that scrolls keeps the arrow keys
  if (e.key.length > 1 && t !== document.body && !t.closest("#steps .step")) return;
  e.preventDefault();
  KEYS[e.key]();
}

// ---------- start

function askKey() {
  $("main").hidden = $("acts").hidden = true;
  $("ask").hidden = false;
  $("key").focus();
}

/** Follow the live run while an agent works on it. Only what changed is drawn again. */
async function follow() {
  if (document.hidden || $("main").hidden) return;
  const turn = S.turn;
  const { runs } = await api("runs");
  if (turn !== S.turn) return;
  if (JSON.stringify(runs) !== JSON.stringify(S.runs)) {
    keep(runs);
    drawRuns();
  }
  if (S.compare || !info() || JSON.stringify(info()) === S.drawn) return;
  const { info: now, steps } = await api("run", { id: S.id });
  if (turn !== S.turn) return;
  const first = !S.steps.length;
  keep(S.runs.map((r) => (r.id === now.id ? now : r)));
  Object.assign(S, { steps, drawn: JSON.stringify(now) });
  drawWrong();
  drawSteps();
  if (first && steps.length) await pick(steps[0].n);
  say(`${nameOf(now)} now has ${count(now.steps, "step")}.`);
}

async function start() {
  const given = new URLSearchParams(location.hash.slice(1)).get("key");
  if (given) {
    sessionStorage.setItem("key", given);
    history.replaceState(null, "", location.pathname);
  }
  S.key = sessionStorage.getItem("key") || "";
  if (!S.key) return askKey();
  try {
    S.runs = (await api("runs")).runs;
    $("ask").hidden = true;
    $("main").hidden = $("acts").hidden = false;
    // the live run, unless nothing has happened there and a saved run was given
    await openRun((S.runs.find((r) => r.steps) || S.runs[0]).id);
    $("bad").textContent = "";
  } catch (e) { fail(e); }
}

document.addEventListener("keydown", onKey);
addEventListener("hashchange", () => { if (location.hash.startsWith("#key=")) start(); });
narrow.addEventListener("change", place);
$("do-compare").addEventListener("click", () => openCompare());
$("do-open").addEventListener("click", () => $("file").click());
$("do-help").addEventListener("click", () => $("help").showModal());
$("do-theme").addEventListener("click", () => theme(dark() ? "light" : "dark"));
$("file").addEventListener("change", (e) => {
  const [file] = e.target.files;
  if (file) busy($("do-open"), "Opening", () => openFile(file));
  e.target.value = "";
});
$("ask").addEventListener("submit", (e) => {
  e.preventDefault();
  sessionStorage.setItem("key", $("key").value.trim());
  $("key").value = "";
  start();
});
theme();
start();
(async () => {
  let gone = false;
  for (;;) {
    await new Promise((done) => setTimeout(done, 3000));
    try { await follow(); if (gone) say("The server answers again."); gone = false; } catch (e) { if (!gone) fail(e); gone = true; }
  }
})();
