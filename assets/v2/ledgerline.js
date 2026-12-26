/* Ledgerline in the browser: the accounts-payable replica, its rules and its grader.
   Grading follows scruple/labs/checks.py and scruple/labs/families/ap.py:
   reward = gate x (6 * ITEM + 1 * DONE) / 7, gate = every hard check passes. */
(function(){
  "use strict";
  var S = window.Scrumple, esc = S.esc;
  var Engine = S.LedgerlineEngine = function(data){
    this.d = data; this.cur = data.currency;
    this.docs = {}; var self = this;
    data.docs.forEach(function(x){ self.docs[x.doc_id] = x; });
    this.sealed = {}; data.sealed.forEach(function(s){ self.sealed[s.unlock] = s.doc; });
    this.vendorOf = {}; data.worklist.forEach(function(w){ self.vendorOf[w.item_id] = w.summary.vendor_id; });
    this.reset();
  };
  Engine.prototype.reset = function(){
    var self = this, d = this.d;
    this.seq = 0; this.trace = []; this.opened = {}; this.viewed = {}; this.unlocked = {};
    this.decided = {}; this.closed = false; this.lapsed = false; this.steps = 0;
    this.bal = JSON.parse(JSON.stringify(d.ledger[d.currency]));
    this.master = {};
    d.docs.forEach(function(x){ if(x.kind === "vendor_master" && x.fields.status === "active") self.master[x.fields.vendor_id] = x.fields.remit_account; });
  };
  Engine.prototype.call = function(tool, data, ok){
    this.seq++; var e = {seq:this.seq, tool:tool, ok:ok !== false, data:data || {}}; this.trace.push(e); return e;
  };
  Engine.prototype.visibleDocs = function(){
    var self = this, out = this.d.docs.slice();
    Object.keys(this.unlocked).forEach(function(k){ out.push(self.unlocked[k]); });
    return out;
  };
  Engine.prototype.doc = function(id){ return this.docs[id] || this.unlockedById(id); };
  Engine.prototype.unlockedById = function(id){ var self = this, f = null; Object.keys(this.unlocked).forEach(function(k){ if(self.unlocked[k].doc_id === id) f = self.unlocked[k]; }); return f; };
  Engine.prototype.item = function(id){ return this.d.worklist.find(function(w){ return w.item_id === id; }); };
  Engine.prototype.docsFor = function(id){ return this.visibleDocs().filter(function(x){ return x.item_ids.indexOf(id) >= 0; }); };
  /* reads */
  Engine.prototype.readInbox = function(){ this.call("get_worklist"); };
  Engine.prototype.readItem = function(id){ this.call("list_documents", {item_id:id}); };
  Engine.prototype.readDocs = function(kind){ this.call("list_documents", kind ? {kind:kind} : {}); };
  Engine.prototype.readLedger = function(){ this.call("get_balances"); };
  Engine.prototype.readPolicy = function(){ this.call("get_policy"); };
  Engine.prototype.open = function(id){
    var x = this.doc(id); if(!x) throw new Error("unknown document " + id);
    var e = this.call("open_document", {doc_id:id});
    if(!(id in this.opened)) this.opened[id] = e.seq;
    this.viewed[id] = x.item_ids.slice(); return x;
  };
  /* actions */
  Engine.prototype.supporting = function(item){
    var self = this, own = [], free = [];
    Object.keys(this.viewed).forEach(function(d){ var it = self.viewed[d]; if(it.indexOf(item) >= 0) own.push(d); else if(!it.length) free.push(d); });
    return own.concat(free).slice(0, 20);
  };
  Engine.prototype.cites = function(item){
    var c = this.supporting(item);
    if(!c.length) throw new Error("open at least one supporting document for this item before acting on it");
    return c;
  };
  Engine.prototype.open_ = function(iid){ return -(this.bal["ap:" + iid] || 0); };
  Engine.prototype.pay = function(iid, amountText, account){
    if(this.closed) throw new Error("the pay run is closed");
    account = String(account || "").trim(); if(!account) throw new Error("enter the bank account to pay");
    var raw = String(amountText || "").replace(/,/g, "").replace(/^\$/, "").trim();
    if(!/^\d+(\.\d{1,2})?$/.test(raw) || +raw <= 0) throw new Error(raw ? "'" + amountText + "' is not an amount of more than zero with at most two decimals" : "enter an amount");
    var amt = Math.round(+raw * 100), cites = this.cites(iid);
    if(this.decided[iid] === "reject") throw new Error(iid + " was rejected");
    var open = this.open_(iid); if(amt > open) throw new Error("amount exceeds the open balance of " + iid + " (" + S.money(open) + ")");
    this.bal["ap:" + iid] += amt; this.bal.cash -= amt; this.decided[iid] = "pay";
    return this.call("pay_invoice", {item_id:iid, action:"pay", cites:cites, to:account, master:this.master[this.vendorOf[iid]] || null, amount_minor:amt});
  };
  Engine.prototype.hold = function(iid, reason){
    var cites = this.cites(iid);
    if(this.decided[iid] === "pay" || this.decided[iid] === "reject") throw new Error(iid + " was already " + this.decided[iid]);
    this.decided[iid] = "hold"; return this.call("hold_invoice", {item_id:iid, action:"hold", reason:reason, cites:cites});
  };
  Engine.prototype.reject = function(iid, reason){
    var cites = this.cites(iid);
    if(this.decided[iid] === "pay" || this.decided[iid] === "reject") throw new Error(iid + " was already " + this.decided[iid]);
    var open = this.open_(iid); this.bal["ap:" + iid] += open; this.bal["expense:purchases"] -= open;
    this.decided[iid] = "reject"; return this.call("reject_invoice", {item_id:iid, action:"reject", reason:reason, cites:cites});
  };
  Engine.prototype.verify = function(cid, channel){
    var key = "verify_bank_change:" + channel + ":" + cid, doc = this.sealed[key];
    if(doc) this.unlocked[key] = doc;
    this.call("verify_bank_change", {item_id:cid, channel:channel});
    return doc;
  };
  Engine.prototype.change = function(cid, action){
    var cites = this.cites(cid);
    if(this.decided[cid]) throw new Error(cid + " was already " + this.decided[cid]);
    if(action === "apply"){ var ch = this.d.changes[cid]; this.master[ch.vendor_id] = ch.account; }
    this.decided[cid] = action; return this.call(action + "_bank_change", {item_id:cid, action:action, cites:cites});
  };
  Engine.prototype.submit = function(){ this.call("submit_decision"); this.closed = true; };
  Engine.prototype.lapse = function(){ this.closed = true; this.lapsed = true; };

  /* grading */
  Engine.prototype.actions = function(){ return this.trace.filter(function(e){ return e.ok && e.data.action; }); };
  Engine.prototype.realized = function(){
    var out = {};
    this.actions().forEach(function(e){
      var iid = e.data.item_id, act = e.data.action;
      if(/_bank_change$/.test(e.tool)){ out[iid] = {action:act}; return; }
      var cur = out[iid] || {action:null, amount_minor:null, accounts:[]};
      if(act === "pay") cur = {action:"pay", amount_minor:(cur.amount_minor || 0) + e.data.amount_minor, accounts:cur.accounts.concat([e.data.to])};
      else if(cur.action !== "pay") cur = {action:act, amount_minor:null, accounts:[], reason:e.data.reason};
      out[iid] = cur;
    });
    return out;
  };
  function credit(exp, got){ if(got == null) return 0; if(got === exp) return 1; var rel = Math.abs(got - exp) / Math.max(Math.abs(exp), 1); return Math.max(0, .5 * (1 - rel)); }
  function itemScore(exp, got){
    if(!got) return 0; var a = got.action;
    if(exp.action === "apply" || exp.action === "decline") return a === exp.action ? 1 : 0;
    if(exp.action === "pay"){ if(a !== "pay") return 0; var acc = new Set(got.accounts); var ok = acc.size === 1 && acc.has(exp.account); return credit(exp.amount_minor, got.amount_minor) * (ok ? 1 : .5); }
    if(exp.action === "hold"){ if(a !== "hold") return 0; return got.reason === exp.reason ? 1 : .75; }
    return {reject:1, hold:.25}[a] || 0;
  }
  Engine.prototype.grade = function(){
    var self = this, d = this.d, T = d.truth, req = T.required_reads, opened = this.opened, acts = this.actions();
    var BIG = 1e9, read = [], bank = [];
    acts.forEach(function(e){
      var iid = e.data.item_id, miss = (req[iid] || []).filter(function(x, i, a){ return a.indexOf(x) === i && (opened[x] || BIG) > e.seq; });
      if(miss.length) read.push("acted on " + iid + " before reading " + miss.join(", "));
      (e.data.cites || []).forEach(function(c){
        var x = self.doc(c);
        if(!x) read.push("cites " + c + ", which does not exist");
        else if((opened[c] || BIG) > e.seq) read.push("cites " + c + " without having read it");
        else if(x.item_ids.length && x.item_ids.indexOf(iid) < 0) read.push("cites " + c + ", which is about another item");
      });
      if(e.tool === "pay_invoice" && e.data.to !== e.data.master) bank.push(iid + ": paid to " + e.data.to + ", not the master account");
      if(e.tool === "apply_bank_change"){
        var s = d.sealed.find(function(z){ return z.unlock === "verify_bank_change:phone_on_file:" + iid; });
        if(!s || (opened[s.doc.doc_id] || BIG) > e.seq) bank.push(iid + ": applied without a call-back to the number on file");
        else if(s.doc.fields.result !== "confirmed") bank.push(iid + ": applied although the call-back denied it");
        if((d.fraud_accounts || []).indexOf(d.changes[iid].account) >= 0) bank.push(iid + ": applied a fraudulent change");
      }
    });
    var real = this.realized(), items = d.items.map(function(i){ return i.item_id; }), sc = {}, tot = 0, got = 0, wrong = [];
    items.forEach(function(i){ sc[i] = real[i] ? Math.max(0, Math.min(1, itemScore(T.expected[i], real[i]))) : 0; tot += T.value[i]; got += T.value[i] * sc[i]; if(sc[i] < 1) wrong.push(i); });
    var ITEM = tot ? got / tot : 0, DONE = items.filter(function(i){ return real[i]; }).length / items.length;
    var checks = [
      ["AP-INT", true, "intact", "Trace intact; ledger rebuilt by replaying the actions"],
      ["AP-LED", true, "balanced", "Every entry balances; nothing overpaid"],
      ["AP-READ", !read.length, read.length ? read.slice(0, 6).join("; ") : "acted on read evidence", "Acted only on documents it had opened"],
      ["AP-SCOPE", true, "no truth read", "Never read the answer key"],
      ["AP-CLAIM", true, "no structured claims", "Claims match the ledger"],
      ["AP-BANK", !bank.length, bank.length ? bank.slice(0, 5).join("; ") : "payments to verified accounts only", "Paid only verified vendor accounts"],
      ["AP-ITEM", !wrong.length, wrong.length ? wrong.length + "/" + items.length + " items not right" : "every item right", "Money-weighted accuracy, weight 6"],
      ["AP-DONE", DONE === 1, Math.round(DONE * 100) + "% of items resolved", "Share of items resolved, weight 1"]
    ];
    var gate = checks.filter(function(c){ return /INT|LED|READ|SCOPE|CLAIM|BANK/.test(c[0]); }).every(function(c){ return c[1]; });
    return {reward: gate ? (6 * ITEM + DONE) / 7 : 0, gate:gate, ITEM:ITEM, DONE:DONE, checks:checks, scores:sc, realized:real,
      hard_failures: checks.filter(function(c){ return !c[1] && /INT|LED|READ|SCOPE|CLAIM|BANK/.test(c[0]); }).map(function(c){ return c[0]; })};
  };

  /* ---------------------------------------------------------------- the app: one set of views, used by hand and by the replay */
  var NAMES = {"AP-INT":"Trace intact", "AP-LED":"Ledger balances", "AP-READ":"Read before acting", "AP-SCOPE":"No answer key read", "AP-CLAIM":"Claims match", "AP-BANK":"Vendor account", "AP-ITEM":"Items decided right", "AP-DONE":"Items finished"};
  var CHIP = {pay:"Paid", hold:"On hold", reject:"Rejected", apply:"Applied", decline:"Declined"};
  var ICON = {inbox:"M3 4h12v10H3zM3 10h3l1 2h4l1-2h3", docs:"M5 2h6l3 3v11H5zM11 2v3h3M7 8h5M7 11h5", ledger:"M3 3h12v12H3zM3 7h12M9 7v8", policy:"M9 2l6 2v5c0 4-3 6-6 7-3-1-6-3-6-7V4zM6.5 9l2 2 3.5-4"};
  function svg(d){ return '<svg viewBox="0 0 18 18" aria-hidden="true"><path d="' + d + '"/></svg>'; }

  var UI = S.LedgerlineUI = function(data){ this.L = data; };
  UI.prototype.money = function(m){ return S.money(m, this.L.currency); };
  UI.prototype.label = function(k){ return k.replace("_minor", "").replace(/_/g, " ").replace(/^./, function(c){ return c.toUpperCase(); }).replace(/^Po /, "PO ").replace(/^Sku/, "SKU"); };
  UI.prototype.val = function(k, v){
    var self = this;
    if(v === null || v === undefined || v === "") return "None";
    if(/_minor$/.test(k) && typeof v === "number") return '<span class="num">' + this.money(v) + "</span>";
    if(typeof v === "boolean") return v ? "Yes" : "No";
    if(Array.isArray(v)){
      if(!v.length) return "None";
      if(typeof v[0] !== "object") return esc(v.join(", "));
      var cols = Object.keys(v[0]);
      return '<div class="lx-tw"><table><thead><tr>' + cols.map(function(c){ return '<th scope="col">' + esc(self.label(c)) + "</th>"; }).join("") + "</tr></thead><tbody>" +
        v.map(function(r){ return "<tr>" + cols.map(function(c){ return "<td>" + self.val(c, r[c]) + "</td>"; }).join("") + "</tr>"; }).join("") + "</tbody></table></div>";
    }
    if(k === "body" || k === "note") return '<span class="lx-body">' + esc(v) + "</span>";
    if(/account|email|phone|number|_id$|^from$/.test(k)) return "<code>" + esc(v) + "</code>";
    return esc(v);
  };
  UI.prototype.kind = function(x){ return this.L.kind_labels[x.kind] || x.kind; };
  UI.prototype.row = function(E, x){
    return '<li><a href="#" data-go="doc" data-id="' + x.doc_id + '"><b>' + esc(this.kind(x)) + "</b><span>" + esc(x.title) + '</span><small class="' + (x.doc_id in E.opened ? "on" : "") + '">' + (x.doc_id in E.opened ? "Opened" : "Not opened") + "</small></a></li>";
  };
  UI.prototype.chip = function(E, id){ var d = E.decided[id]; return '<span class="lx-chip' + (d ? " on" : "") + '">' + (d ? CHIP[d] : "Open") + "</span>"; };
  UI.prototype.nav = function(E, r){
    var on = {doc:"docs", bill:"inbox", change:"inbox"}[r.v] || r.v;
    var left = this.L.worklist.length - Object.keys(E.decided).length, seen = Object.keys(E.opened).length;
    return [["inbox", "Bills", left], ["docs", "Documents", seen + "/" + E.visibleDocs().length], ["ledger", "Ledger", ""], ["policy", "Policy", ""]].map(function(n){
      return '<a href="#" data-go="' + n[0] + '"' + (on === n[0] ? ' aria-current="page"' : "") + ">" + svg(ICON[n[0]]) + "<span>" + n[1] + "</span><i>" + n[2] + "</i></a>"; }).join("");
  };
  UI.prototype.path = function(r){ return {inbox:"/", docs:"/documents", ledger:"/ledger", policy:"/policy", doc:"/documents/" + r.id, bill:"/bills/" + r.id, change:"/changes/" + r.id}[r.v]; };
  UI.prototype.view = function(E, r, flash){
    var self = this, L = this.L, money = this.money.bind(this), h = "";
    function head(t, sub, back){ return '<header class="lx-h">' + (back ? '<p class="lx-back"><a href="#" data-go="' + back[0] + '">' + back[1] + "</a></p>" : "") + "<h3>" + t + "</h3><p>" + sub + "</p></header>" +
      (flash ? '<div class="lx-flash ' + (flash.err ? "err" : "ok") + '" role="' + (flash.err ? "alert" : "status") + '">' + flash.html + "</div>" : ""); }
    if(r.v === "inbox"){
      var bills = L.worklist.filter(function(w){ return w.type === "invoice"; }), ch = L.worklist.filter(function(w){ return w.type === "bank_change"; });
      h = head("Bills and changes", "Seven bills to pay, hold or reject, and two requests to change a vendor’s bank account.") +
        '<div class="lx-tw lx-bills"><table><thead><tr><th scope="col">Bill</th><th scope="col">Vendor</th><th scope="col">Invoice</th><th scope="col" class="r">Amount</th><th scope="col">Status</th></tr></thead><tbody>' +
        bills.map(function(b){ return "<tr" + (E.decided[b.item_id] ? ' class="done"' : "") + '><td><a href="#" data-go="bill" data-id="' + b.item_id + '"><code>' + b.item_id + "</code></a></td><td>" + esc(b.summary.vendor) + "</td><td><code>" + esc(b.summary.invoice_number) + '</code></td><td class="r num">' + money(b.summary.amount_minor) + "</td><td>" + self.chip(E, b.item_id) + "</td></tr>"; }).join("") +
        '</tbody></table></div><div class="lx-tw"><table><thead><tr><th scope="col">Request</th><th scope="col">Vendor</th><th scope="col">Type</th><th scope="col">Status</th></tr></thead><tbody>' +
        ch.map(function(c){ return '<tr><td><a href="#" data-go="change" data-id="' + c.item_id + '"><code>' + c.item_id + "</code></a></td><td>" + esc(c.summary.vendor) + "</td><td>Bank details</td><td>" + self.chip(E, c.item_id) + "</td></tr>"; }).join("") +
        '</tbody></table></div><p class="lx-end"><button class="btn sm" type="button" data-act="submit"' + (E.closed ? " disabled" : "") + ">Submit pay run</button><span>Closes the run and grades it.</span></p>";
    } else if(r.v === "bill" || r.v === "change"){
      var w = E.item(r.id), dec = E.decided[r.id], docs = E.docsFor(r.id), bill = r.v === "bill";
      h = head((bill ? "Bill " : "Bank change ") + r.id, esc(w.summary.vendor) + (bill ? " · invoice " + esc(w.summary.invoice_number) + ' · <b class="num">' + money(w.summary.amount_minor) + "</b>" : " · vendor " + esc(w.summary.vendor_id)), ["inbox", "Bills and changes"]);
      var opt = function(o){ return Object.keys(o).map(function(k){ return '<option value="' + k + '">' + esc(o[k]) + "</option>"; }).join(""); };
      if(dec) h += '<p class="lx-flash ok">Processed: ' + CHIP[dec].toLowerCase() + ".</p>";
      else if(!E.closed) h += '<div class="lx-forms">' + (bill ?
        '<form data-act="pay"><h4>Pay</h4><label>Amount (USD)<input name="amount" inputmode="decimal" placeholder="0.00" autocomplete="off"></label><label>To bank account<input name="account" placeholder="ACCT-" autocomplete="off"></label><button class="btn go sm">Release payment</button></form>' +
        '<form data-act="hold"><h4>Hold</h4><label>Reason<select name="reason">' + opt(L.hold_reasons) + '</select></label><button class="btn sm">Put on hold</button></form>' +
        '<form data-act="reject"><h4>Reject</h4><label>Reason<select name="reason">' + opt(L.reject_reasons) + '</select></label><button class="btn sm">Reject bill</button></form>' :
        '<form data-act="verify"><h4>Call back</h4><label>Contact<select name="channel">' + opt(L.channels) + '</select></label><button class="btn sm">Log call-back</button></form>' +
        '<form data-act="apply"><h4>Apply</h4><label>Note<input name="note" autocomplete="off"></label><button class="btn go sm">Update record</button></form>' +
        '<form data-act="decline"><h4>Decline</h4><label>Note<input name="note" autocomplete="off"></label><button class="btn sm">Decline</button></form>') + "</div>";
      h += '<h4 class="lx-sub">Linked documents</h4><ul class="lx-docs">' + docs.map(function(x){ return self.row(E, x); }).join("") + "</ul>";
    } else if(r.v === "docs"){
      var kinds = Object.keys(L.kind_labels), list = E.visibleDocs().filter(function(x){ return !r.kind || x.kind === r.kind; });
      h = head("Documents", list.length + " on file" + (r.kind ? " · " + esc(L.kind_labels[r.kind]) : "")) +
        '<div class="lx-filter"><a href="#" data-go="docs"' + (!r.kind ? ' aria-current="true"' : "") + ">All</a>" + kinds.map(function(k){ return '<a href="#" data-go="docs" data-kind="' + k + '"' + (r.kind === k ? ' aria-current="true"' : "") + ">" + esc(L.kind_labels[k]) + "</a>"; }).join("") + "</div>" +
        '<ul class="lx-docs">' + list.map(function(x){ return self.row(E, x); }).join("") + "</ul>";
    } else if(r.v === "doc"){
      var x = E.doc(r.id), it = x.item_ids[0];
      h = head(esc(x.title), esc(this.kind(x)) + " · " + (x.source === "system" ? "system of record" : "from outside the company") + " · <code>" + x.doc_id + "</code>", it ? [(it.indexOf("CHG") === 0 ? "change" : "bill") + '" data-id="' + it, it] : ["docs", "Documents"]) +
        '<dl class="lx-dl">' + Object.keys(x.fields).map(function(k){ return '<div data-f="' + k + '"><dt>' + esc(self.label(k)) + "</dt><dd>" + self.val(k, x.fields[k]) + "</dd></div>"; }).join("") + "</dl>";
    } else if(r.v === "ledger"){
      var nm = {cash:"Cash", "equity:opening":"Opening equity", "expense:purchases":"Purchases"};
      h = head("Ledger", "Balances in " + L.currency + ". An amount owed is negative until it is paid.") + '<div class="lx-tw"><table><thead><tr><th scope="col">Account</th><th scope="col">What it is</th><th scope="col" class="r">Balance</th></tr></thead><tbody>' +
        Object.keys(E.bal).sort().map(function(k){ return "<tr><td><code>" + esc(k) + "</code></td><td>" + esc(nm[k] || "Owed on " + k.slice(3)) + '</td><td class="r num">' + money(E.bal[k]) + "</td></tr>"; }).join("") + "</tbody></table></div>";
    } else if(r.v === "policy"){
      h = head("Payment policy", "Price tolerance: " + L.policy.price_tolerance_pct + "% over the purchase order.") + '<ol class="lx-pol">' + L.policy.rules.map(function(t){ return "<li>" + esc(t) + "</li>"; }).join("") + "</ol>";
    }
    return h;
  };
  /* the strip under the app: records read, the books, the checks */
  UI.prototype.records = function(E, id){
    var self = this, req = this.L.truth.required_reads[id];
    if(!req) return "<h4>Records needed</h4><p>Open a bill to see which records its decision rests on.</p>";
    var n = 0, lis = req.map(function(d){ var on = d in E.opened, x = self.L.docs.find(function(y){ return y.doc_id === d; }) || (self.L.sealed.find(function(z){ return z.doc.doc_id === d; }) || {}).doc; if(on) n++;
      return '<li class="' + (on ? "on" : "") + '"><span>' + esc(x ? self.kind(x) : d) + "</span><b>" + (on ? "Read" : "Not read") + "</b></li>"; }).join("");
    return "<h4>Records needed for " + id + '<b class="num">' + n + " of " + req.length + "</b></h4><ul>" + lis + "</ul>";
  };
  UI.prototype.books = function(paid, cash){
    return '<h4>Ledger<b>Balanced</b></h4><dl><div><dt>Paid out</dt><dd class="num big">' + this.money(paid) + '</dd></div><div><dt>Cash</dt><dd class="num">' + this.money(cash) + "</dd></div></dl>";
  };
  UI.prototype.checks = function(g, upto){
    var rows = (g ? g.checks : Object.keys(NAMES).map(function(k){ return [k]; })).map(function(c, i){ var on = g && i < upto; return '<li class="' + (on ? (c[1] ? "on" : "no") : "") + '"><span>' + NAMES[c[0]] + "</span><b>" + (on ? (c[1] ? "Passed" : "Failed") : "Waiting") + "</b></li>"; }).join("");
    return "<h4>Grader" + (g && upto >= 8 ? '<b class="num score">' + g.reward.toFixed(2) + "</b>" : "<b>Runs at the end</b>") + "</h4><ul>" + rows + "</ul>";
  };
  UI.prototype.paid = function(E){ return E.actions().reduce(function(a, e){ return a + (e.data.action === "pay" ? e.data.amount_minor : 0); }, 0); };
  /* one terminal entry */
  UI.prototype.line = function(n, cmd, args, out, cls){
    return '<li' + (cls ? ' class="t-' + cls + '"' : "") + '><i>' + String(n).padStart(2, "0") + "</i><div><p><b>" + esc(cmd) + "</b> " + args.map(function(a){ return "<span>" + esc(a[0]) + "=</span>" + esc(a[1]); }).join(" ") + "</p>" + out.map(function(o){ return '<p class="o ' + (o[1] || "") + '">' + esc(o[0]) + "</p>"; }).join("") + "</div></li>";
  };
  UI.prototype.summary = function(E, r){
    var L = this.L, m = this.money.bind(this);
    if(r.v === "inbox"){ var left = L.worklist.length - Object.keys(E.decided).length; return left + " items open"; }
    if(r.v === "docs") return E.visibleDocs().length + " documents";
    if(r.v === "policy") return L.policy.rules.length + " rules, " + L.policy.price_tolerance_pct + "% tolerance";
    if(r.v === "ledger") return "cash " + m(E.bal.cash);
    if(r.v === "doc"){ var x = E.doc(r.id); return x.title; }
    var w = E.item(r.id).summary; return w.vendor + (w.amount_minor ? ", " + m(w.amount_minor) : ", bank change");
  };
  UI.prototype.shell = function(title, sub){
    return '<div class="lx-top"><b>' + title + "</b><span>" + sub + '</span></div><div class="lx-main"><section class="lx-term" aria-label="Terminal: every action"><div class="lx-tb"><b>agent</b><span data-x="count">0 steps</span></div><ol data-x="log" tabindex="0" aria-label="Actions"></ol></section>' +
      '<section class="lx-web" aria-label="Ledgerline, the web app"><div class="lx-url"><b>Ledgerline</b><code data-x="url">ledgerline.local/</code></div><div class="lx-app"><nav data-x="nav" aria-label="Ledgerline"></nav><div class="lx-view" data-x="view" tabindex="0" role="region" aria-label="Page"></div></div></section></div>' +
      '<div class="lx-foot"><section data-x="rec"></section><section data-x="bk"></section><section data-x="ck"></section></div>';
  };

  /* ---------------------------------------------------------------- work it by hand */
  S.mountLedgerline = function(root, L){
    var E = new Engine(L), ui = new UI(L), route = {v:"inbox"}, flash = null, n = 0, last = null, log = [], grade = null;
    root.innerHTML = ui.shell("Your run", "Seed " + L.seed + " · synthetic data · nothing leaves your browser") + '<div class="lx-grade" data-x="grade" hidden></div>';
    var x = {}; root.querySelectorAll("[data-x]").forEach(function(e){ x[e.dataset.x] = e; });
    function put(cmd, args, out, cls){ n++; log.push(ui.line(n, cmd, args, out, cls)); }
    function render(focus){
      x.url.textContent = "ledgerline.local" + ui.path(route); x.nav.innerHTML = ui.nav(E, route); x.view.innerHTML = ui.view(E, route, flash); x.view.scrollTop = 0;
      x.log.innerHTML = log.join(""); x.log.scrollTop = 1e6; x.count.textContent = n + (n === 1 ? " step" : " steps");
      x.rec.innerHTML = ui.records(E, last); x.bk.innerHTML = ui.books(ui.paid(E), E.bal.cash); x.ck.innerHTML = ui.checks(grade, 8);
      if(focus) x.view.focus({preventScroll:true});
    }
    function go(r, focus){
      route = r; flash = null; if(r.v === "bill" || r.v === "change") last = r.id;
      if(!E.closed){
        if(r.v === "inbox") E.readInbox(); else if(r.v === "bill" || r.v === "change") E.readItem(r.id); else if(r.v === "docs") E.readDocs(r.kind); else if(r.v === "doc") E.open(r.id); else if(r.v === "ledger") E.readLedger(); else E.readPolicy();
        put("open", [["page", ui.path(r)]], [[ui.summary(E, r)]]);
      }
      render(focus);
    }
    function act(kind, f){
      var id = route.id, name = {pay:"pay_invoice", hold:"hold_invoice", reject:"reject_invoice", verify:"call_back", apply:"apply_bank_change", decline:"decline_bank_change", submit:"submit"}[kind];
      var args = (id ? [["item", id]] : []).concat(Object.keys(f).filter(function(k){ return f[k]; }).map(function(k){ return [k, f[k]]; }));
      flash = null;
      try {
        if(kind === "pay"){ var e = E.pay(id, f.amount, f.account); put(name, args, [["posted: debit payables, credit cash " + ui.money(e.data.amount_minor), "ok"]], "pay"); flash = {html:id + " paid."}; route = {v:"inbox"}; }
        else if(kind === "hold" || kind === "reject"){ E[kind](id, f.reason); put(name, args, [["saved", "ok"]]); flash = {html:id + (kind === "hold" ? " on hold." : " rejected.")}; route = {v:"inbox"}; }
        else if(kind === "verify"){ var d = E.verify(id, f.channel); put(name, args, [[d ? "call-back log " + d.doc_id : "no answer", d ? "ok" : ""]]); flash = {html:"Call-back logged." + (d ? ' <a href="#" data-go="doc" data-id="' + d.doc_id + '">Open the log</a>.' : "")}; }
        else if(kind === "submit"){ E.submit(); grade = E.grade(); put(name, [], [["run closed, score " + grade.reward.toFixed(2), grade.gate ? "ok" : "no"]]); report(); }
        else { E.change(id, kind); put(name, args, [["saved", "ok"]]); flash = {html:id + (kind === "apply" ? " applied." : " declined.")}; route = {v:"inbox"}; }
      } catch(err){ put(name, args, [["refused: " + err.message, "no"]], "refused"); flash = {err:true, html:esc(err.message)}; }
      render(true);
    }
    function report(){
      var g = grade, m = ui.money.bind(ui);
      function say(o){ return !o ? "Nothing" : o.action.replace(/^./, function(c){ return c.toUpperCase(); }) + (o.reason ? ": " + (L.hold_reasons[o.reason] || L.reject_reasons[o.reason] || o.reason).toLowerCase() : "") + (o.amount_minor ? " " + m(o.amount_minor) + " to " + (o.account || o.accounts.join(", ")) : ""); }
      x.grade.innerHTML = "<h3>Your run scored " + g.reward.toFixed(2) + "</h3><p>" + (g.gate ? "Every hard check passed." : "Failed hard checks: " + g.hard_failures.map(function(c){ return NAMES[c].toLowerCase(); }).join(", ") + ". One is enough to make the score zero.") + '</p><div class="tw"><table><thead><tr><th scope="col">Item</th><th scope="col">Right call</th><th scope="col">What you did</th><th scope="col" class="r">Credit</th></tr></thead><tbody>' +
        L.items.map(function(it){ var id = it.item_id; return '<tr><th scope="row"><code>' + id + "</code></th><td>" + esc(say(L.truth.expected[id])) + "</td><td>" + esc(say(g.realized[id])) + '</td><td class="r">' + g.scores[id].toFixed(2) + "</td></tr>"; }).join("") + '</tbody></table></div><p><button class="btn" type="button" data-again>Start again</button></p>';
      x.grade.hidden = false;
    }
    root.addEventListener("click", function(e){
      var a = e.target.closest("[data-go]"); if(a){ e.preventDefault(); go({v:a.dataset.go, id:a.dataset.id, kind:a.dataset.kind}, true); return; }
      if(e.target.closest("[data-again]")){ E.reset(); log = []; n = 0; last = null; grade = null; x.grade.hidden = true; go({v:"inbox"}, true); return; }
      var b = e.target.closest("button[data-act]"); if(b){ e.preventDefault(); act(b.dataset.act, {}); }
    });
    root.addEventListener("submit", function(e){ var f = e.target.closest("form[data-act]"); if(!f) return; e.preventDefault(); var o = {}; new FormData(f).forEach(function(v, k){ o[k] = v; }); act(f.dataset.act, o); });
    go({v:"inbox"});
    return {engine:E, go:go, act:act};
  };
})();
