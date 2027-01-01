/* Scrumple: the demo on /network/. pay.js holds the rule, and decides. This file hands it the payment that was chosen, and prints its answer. */
(function(){
  "use strict";
  const S = window.Scrumple, P = window.ScrumplePay, d = document;
  const ANSWER = {approve:["ok", "Approve", "The payment may go."], hold:["na", "Hold", "A person looks first."], stop:["no", "Stop", "No money moves."]};
  const RESULT = {ok:["ok", "Agrees"], fail:["no", "Problem"], conflict:["no", "Disagrees"], missing:["na", "Not confirmed"], ignored:["na", "Has no say"], waived:["ok", "Accepted"]};
  const WHO = {principal:"Your rule", policy:"Your limits", record:"Your records", bank:"Your payments", payee:"The seller", message:"An email", agent:"The agent"};
  const NAME = {owed:"amount due", plan:"how often", payee:"seller"};
  const st = ([kind, word]) => `<span class="st ${kind}">${word}</span>`;
  const masked = (account) => "****" + account.slice(-4);  // as `mask` in pay/receipt.py

  /* the payment that was picked, and the rule's answer to it */
  S.decideDemo = async function(data, pick){
    const intent = Object.assign({}, data.intent, ...data.controls.map((c, i) => c.options[pick[i]].set));
    const terms = data.cases[pick.join("-")].map((i) => data.terms[i]);
    return {intent, decision: await P.decide(intent, terms, {now: data.now})};
  };

  /* the answer as HTML: one line, and the paper */
  S.show = function({intent, decision}){
    const row = (a, b) => `<tr><th scope="row">${a}</th><td>${b}</td></tr>`;
    const said = decision.findings.filter((f) => f.result !== "ok"), why = said.filter((f) => f.result !== "ignored").length;
    const name = (f) => NAME[f.about] || f.about.replaceAll("_", " ");
    const agreed = {};
    for(const f of decision.findings) if(f.result === "ok") (agreed[WHO[f.source]] ||= new Set()).add(name(f));
    const list = Object.entries(agreed).map(([who, facts]) => row(who, [...facts].join(", ")));
    return {
      answer: `${st(ANSWER[decision.verdict])}<span>${ANSWER[decision.verdict][2]}${why ? ` ${why} ${why === 1 ? "reason" : "reasons"}.` : ""}</span>`,
      paper: `<table><caption class="sr">The payment</caption><tbody>${row("Pay", `<b data-amount>${S.money(intent.amount_minor, intent.currency)}</b>`)}${row("To", S.esc(intent.payee))}${row("Account", masked(intent.account))}${row("For", S.esc(intent.reference))}${row("Answer", ANSWER[decision.verdict][1])}</tbody></table>
<div><h4>What stands out</h4><ul class="verdicts">${said.map((f) => `<li><span>${S.esc(f.text)} <small>${WHO[f.source] || "Nobody spoke"}</small></span>${st(RESULT[f.result])}</li>`).join("") || "<li>Nothing. Every fact that was compared agrees.</li>"}</ul></div>
<div><h4>What agrees</h4><table><tbody>${list.join("")}</tbody></table></div>`
    };
  };

  /* a receipt in the shape of `body_for` in pay/receipt.py */
  S.signDemo = async function(keys, {intent, decision}){
    const whole = P.fullIntent(intent), body = {schema:"scrumple.receipt/1", tenant:"demo", seq:0, prev:"0".repeat(64), mode:"enforce", intent:{...whole, account:masked(whole.account)}, decision};
    const made = await crypto.subtle.sign("Ed25519", keys.privateKey, P.canonical(body)), key = (await crypto.subtle.exportKey("jwk", keys.publicKey)).x;
    const signature = btoa(String.fromCharCode(...new Uint8Array(made))).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
    return {receipt: {body, kid: await P.thumbprint(key), signature}, key};
  };

  const box = d.getElementById("demo-data");
  if(!box || !P || !(window.crypto && crypto.subtle)) return;
  const data = JSON.parse(box.textContent), form = d.getElementById("ask"), at = (k) => d.querySelector(`[data-${k}]`), change = at("change");
  const key = crypto.subtle.generateKey("Ed25519", true, ["sign", "verify"]).catch(() => null);
  let turn = 0, signed = null, changed = false;

  function fill(el, html){ if(el.innerHTML !== html) el.innerHTML = html; }  // the same words again would be read out again
  async function check(){
    const now = turn, paper = structuredClone(signed.receipt);
    if(changed) paper.body.intent.amount_minor += 50000;
    const good = await P.verifyReceipt(paper, signed.key);
    if(now !== turn) return;
    at("amount").textContent = S.money(paper.body.intent.amount_minor, paper.body.intent.currency);
    fill(at("seal"), good ? st(["ok", "The signature fits this paper"]) : st(["no", "The signature does not fit: the paper was changed"]));
    at("json").textContent = JSON.stringify({receipt: paper, public_key: signed.key}, null, 1);
    change.textContent = changed ? "Put the amount back" : "Change the amount on the paper";
  }
  async function draw(){
    const mine = ++turn, picked = new FormData(form), made = await S.decideDemo(data, data.controls.map((c) => +picked.get(c.key))), keys = await key;
    const next = keys && await S.signDemo(keys, made);
    if(mine !== turn) return;  // somebody chose again in the meantime
    const shown = S.show(made);
    fill(at("answer"), shown.answer); fill(at("paper"), shown.paper);
    signed = next; changed = false;
    if(!signed){ at("seal").textContent = "This browser cannot make this kind of signature (Ed25519), so there is no receipt here. The answer does not depend on it."; return; }
    change.hidden = at("raw").hidden = at("note").hidden = false;
    await check();
  }
  form.addEventListener("change", draw);
  form.addEventListener("reset", () => setTimeout(draw));
  change.addEventListener("click", () => { changed = !changed; check(); });
  draw();
})();
