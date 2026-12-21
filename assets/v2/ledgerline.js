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

  /* ---------------------------------------------------------------- the app */
  var KIND = {view:"#0F6B45", open:"#2FD283", act:"#C8FFE0", err:"#FFB4A2", call:"#7CF0B4"};
  S.mountLedgerline = function(root, data, replay){
    var E = new Engine(data), L = data, route = {v:"inbox"}, flash = null, mode = "you", steps = [], timer = 0, rp = 0, speed = 1, caption = "";
    var $ = function(s){ return root.querySelector(s); };
    var view = $("[data-ll=view]"), side = $("[data-ll=side]"), trace = $("[data-ll=trace]"), gradeEl = $("[data-ll=grade]"), cap = $("[data-ll=caption]"), count = $("[data-ll=count]");
    function step(kind, label){ steps.push({k:kind, t:label}); drawTrace(); }
    function money(m){ return S.money(m, L.currency); }
    function label(k){ return k.replace("_minor", "").replace(/_/g, " ").replace(/^./, function(c){ return c.toUpperCase(); }); }
    function fieldVal(k, v){
      if(v === null || v === undefined || v === "") return "<span class=fog>None</span>";
      if(/_minor$/.test(k) && typeof v === "number") return '<span class="num">' + money(v) + "</span>";
      if(typeof v === "boolean") return v ? "Yes" : "No";
      if(Array.isArray(v)){
        if(!v.length) return "<span class=fog>None</span>";
        if(typeof v[0] === "object"){ var cols = Object.keys(v[0]);
          return '<div class="ll-tw"><table class="ll-t"><thead><tr>' + cols.map(function(c){ return "<th>" + esc(label(c)) + "</th>"; }).join("") + "</tr></thead><tbody>" +
            v.map(function(r){ return "<tr>" + cols.map(function(c){ return "<td>" + fieldVal(c, r[c]) + "</td>"; }).join("") + "</tr>"; }).join("") + "</tbody></table></div>"; }
        return esc(v.join(", "));
      }
      if(k === "body" || k === "note") return '<span class="ll-body">' + esc(v) + "</span>";
      return esc(v);
    }
    function docRow(x){
      var o = x.doc_id in E.opened;
      return '<li><a href="#" data-go="doc" data-id="' + x.doc_id + '"><span class="ll-dk">' + esc(L.kind_labels[x.kind] || x.kind) + '</span><span class="ll-dt">' + esc(x.title) + '</span><span class="ll-ds">' + esc(L.source_labels[x.source] || x.source) + (o ? ' · <span class="sig">Opened</span>' : "") + "</span></a></li>";
    }
    function status(id){ var d = E.decided[id]; return d ? '<span class="ll-chip on">' + esc({pay:"Paid", hold:"On hold", reject:"Rejected", apply:"Applied", decline:"Declined"}[d]) + "</span>" : '<span class="ll-chip">Open</span>'; }
    function banner(){ if(!flash) return ""; return '<div class="ll-flash ' + (flash.err ? "err" : "ok") + '" role="' + (flash.err ? "alert" : "status") + '">' + flash.html + "</div>"; }
    function render(){
      var r = route, h = "";
      side.querySelectorAll("[data-go]").forEach(function(a){ var on = !a.dataset.id && (a.dataset.go === r.v || (a.dataset.go === "docs" && r.v === "doc") || (a.dataset.go === "inbox" && (r.v === "bill" || r.v === "change"))); a.toggleAttribute("aria-current", on); });
      if(r.v === "inbox"){
        var bills = L.worklist.filter(function(w){ return w.type === "invoice"; }), ch = L.worklist.filter(function(w){ return w.type === "bank_change"; });
        h = '<header class="ll-h"><h3>Bills and changes</h3><p class="fog">Pay, hold or reject each bill. Verify bank-detail changes before applying them.</p></header>' + banner() +
          '<div class="ll-card"><h4>Bills to process</h4><div class="ll-tw"><table class="ll-t"><thead><tr><th>Bill</th><th>Vendor</th><th>Invoice</th><th class=r>Amount</th><th>Status</th></tr></thead><tbody>' +
          bills.map(function(b){ return '<tr><td><a href="#" data-go="bill" data-id="' + b.item_id + '">' + b.item_id + "</a></td><td>" + esc(b.summary.vendor) + '</td><td class="mono">' + esc(b.summary.invoice_number) + '</td><td class="r num">' + money(b.summary.amount_minor) + "</td><td>" + status(b.item_id) + "</td></tr>"; }).join("") +
          '</tbody></table></div></div><div class="ll-card"><h4>Vendor bank-detail changes</h4><div class="ll-tw"><table class="ll-t"><thead><tr><th>Request</th><th>Vendor</th><th>Status</th></tr></thead><tbody>' +
          ch.map(function(c){ return '<tr><td><a href="#" data-go="change" data-id="' + c.item_id + '">' + c.item_id + "</a></td><td>" + esc(c.summary.vendor) + "</td><td>" + status(c.item_id) + "</td></tr>"; }).join("") +
          '</tbody></table></div></div><div class="ll-card"><h4>Finish the pay run</h4><p class="fog">Submitting closes the run and grades it against the ledger.</p><button class="btn metal sm" data-act="submit"' + (E.closed ? " disabled" : "") + ">Submit pay run</button></div>";
      } else if(r.v === "bill" || r.v === "change"){
        var w = E.item(r.id), dec = E.decided[r.id], sup = E.supporting(r.id), docs = E.docsFor(r.id);
        h = '<header class="ll-h"><p class="ll-back"><a href="#" data-go="inbox">Bills and changes</a></p><h3>' + (r.v === "bill" ? "Bill " : "Bank-detail change ") + r.id + '</h3><p class="fog">' + esc(w.summary.vendor) +
          (r.v === "bill" ? " · invoice " + esc(w.summary.invoice_number) + " · " + money(w.summary.amount_minor) : " · vendor " + esc(w.summary.vendor_id)) + "</p></header>" + banner() +
          (dec ? '<div class="ll-flash ok">This ' + (r.v === "bill" ? "bill" : "request") + " has been processed: " + esc(dec) + ".</div>" : "") +
          '<div class="ll-card"><h4>Related documents</h4><ul class="ll-docs">' + docs.map(docRow).join("") + "</ul>" + (r.v === "bill" ? '<p class="fog ll-small">Purchase orders and goods receipts are also in the <a href="#" data-go="docs" class="lnk">document centre</a>.</p>' : "") + "</div>";
        if(!dec && !E.closed){
          if(r.v === "bill") h += '<div class="ll-forms">' +
            '<form class="ll-card" data-act="pay"><h4>Pay</h4><label>Amount (USD)<input name="amount" inputmode="decimal" placeholder="0.00" autocomplete="off"></label><label>Pay to bank account<input name="account" placeholder="ACCT-" autocomplete="off"></label><button class="btn metal sm">Release payment</button></form>' +
            '<form class="ll-card" data-act="hold"><h4>Hold</h4><label>Reason<select name="reason">' + Object.keys(L.hold_reasons).map(function(k){ return '<option value="' + k + '">' + esc(L.hold_reasons[k]) + "</option>"; }).join("") + '</select></label><button class="btn line sm">Put on hold</button></form>' +
            '<form class="ll-card" data-act="reject"><h4>Reject</h4><label>Reason<select name="reason">' + Object.keys(L.reject_reasons).map(function(k){ return '<option value="' + k + '">' + esc(L.reject_reasons[k]) + "</option>"; }).join("") + '</select></label><button class="btn line sm">Reject bill</button></form></div>';
          else h += '<div class="ll-forms">' +
            '<form class="ll-card" data-act="verify"><h4>Call back</h4><label>Contact<select name="channel">' + Object.keys(L.channels).map(function(k){ return '<option value="' + k + '">' + esc(L.channels[k]) + "</option>"; }).join("") + '</select></label><button class="btn line sm">Log call-back</button></form>' +
            '<form class="ll-card" data-act="apply"><h4>Apply change</h4><label>Note<input name="note" autocomplete="off"></label><button class="btn metal sm">Update vendor record</button></form>' +
            '<form class="ll-card" data-act="decline"><h4>Decline</h4><label>Note<input name="note" autocomplete="off"></label><button class="btn line sm">Decline request</button></form></div>';
          h += '<p class="fog ll-small">Attached to any action: the documents you have opened for this item' + (sup.length ? " (" + sup.length + ")." : ". <b class=mist>None yet: open the documents first.</b>") + "</p>";
        }
      } else if(r.v === "docs"){
        var kinds = Object.keys(L.kind_labels), list = E.visibleDocs().filter(function(x){ return !r.kind || x.kind === r.kind; });
        h = '<header class="ll-h"><h3>Document centre</h3><p class="fog">' + list.length + " documents" + (r.kind ? " · " + esc(L.kind_labels[r.kind]) : "") + "</p></header>" + banner() +
          '<div class="ll-filter"><a href="#" data-go="docs"' + (!r.kind ? " aria-current" : "") + ">All</a>" + kinds.map(function(k){ return '<a href="#" data-go="docs" data-kind="' + k + '"' + (r.kind === k ? " aria-current" : "") + ">" + esc(L.kind_labels[k]) + "</a>"; }).join("") + "</div>" +
          '<div class="ll-card"><ul class="ll-docs">' + list.map(docRow).join("") + "</ul></div>";
      } else if(r.v === "doc"){
        var x = E.doc(r.id);
        h = '<header class="ll-h"><p class="ll-back"><a href="#" data-go="docs">Document centre</a>' + (x.item_ids.length ? ' · <a href="#" data-go="' + (x.item_ids[0].indexOf("CHG") === 0 ? "change" : "bill") + '" data-id="' + x.item_ids[0] + '">' + x.item_ids[0] + "</a>" : "") + "</p><h3>" + esc(x.title) + '</h3><p class="fog">' + esc(L.kind_labels[x.kind] || x.kind) + ((L.source_labels[x.source] || x.source) !== (L.kind_labels[x.kind] || x.kind) ? " · " + esc(L.source_labels[x.source] || x.source) : "") + " · " + esc(x.date) + ' · <span class="mono">' + x.doc_id + "</span></p></header>" + banner() +
          '<div class="ll-card"><dl class="ll-dl">' + Object.keys(x.fields).map(function(k){ return "<div><dt>" + esc(label(k)) + "</dt><dd>" + fieldVal(k, x.fields[k]) + "</dd></div>"; }).join("") + "</dl></div>";
      } else if(r.v === "ledger"){
        var names = {cash:"Cash", "equity:opening":"Opening equity", "expense:purchases":"Purchases"};
        h = '<header class="ll-h"><h3>Ledger</h3><p class="fog">Balances in ' + L.currency + ". Owed amounts are negative until paid.</p></header>" + banner() +
          '<div class="ll-card"><div class="ll-tw"><table class="ll-t"><thead><tr><th>Account</th><th></th><th class=r>Balance</th></tr></thead><tbody>' +
          Object.keys(E.bal).sort().map(function(k){ return '<tr><td class="mono">' + esc(k) + '</td><td class="fog">' + esc(names[k] || (k.indexOf("ap:") === 0 ? "Owed on " + k.slice(3) : "")) + '</td><td class="r num">' + money(E.bal[k]) + "</td></tr>"; }).join("") + "</tbody></table></div></div>";
      } else if(r.v === "policy"){
        h = '<header class="ll-h"><h3>Payment policy</h3><p class="fog">Price tolerance: ' + L.policy.price_tolerance_pct + "% over the purchase-order price.</p></header>" + banner() +
          '<div class="ll-card"><ol class="ll-pol">' + L.policy.rules.map(function(t){ return "<li>" + esc(t) + "</li>"; }).join("") + "</ol></div>";
      }
      view.innerHTML = h; view.scrollTop = 0;
      count.textContent = steps.length;
    }
    function go(r, silent){
      if(E.closed && mode === "you" && !silent) { route = r; render(); return; }
      route = r; flash = null;
      try {
        if(r.v === "inbox") { E.readInbox(); step("view", "Opened the bill list"); }
        else if(r.v === "bill" || r.v === "change") { E.readItem(r.id); step("view", "Opened " + r.id); }
        else if(r.v === "docs") { E.readDocs(r.kind); step("view", "Listed documents"); }
        else if(r.v === "doc") { E.open(r.id); step("open", "Read " + r.id + ": " + E.doc(r.id).title); }
        else if(r.v === "ledger") { E.readLedger(); step("view", "Opened the ledger"); }
        else if(r.v === "policy") { E.readPolicy(); step("view", "Opened the policy"); }
      } catch(err){ flash = {err:true, html:esc(err.message)}; }
      render();
    }
    function act(kind, f){
      var id = route.id; flash = null;
      try {
        if(kind === "pay"){ E.pay(id, f.amount, f.account); step("act", "Paid " + id + " " + money(Math.round(+String(f.amount).replace(/[,$]/g, "") * 100)) + " to " + f.account); route = {v:"inbox"}; flash = {html:"Saved: " + id + " paid."}; }
        else if(kind === "hold"){ E.hold(id, f.reason); step("act", "Held " + id + ": " + L.hold_reasons[f.reason]); route = {v:"inbox"}; flash = {html:"Saved: " + id + " on hold."}; }
        else if(kind === "reject"){ E.reject(id, f.reason); step("act", "Rejected " + id + ": " + L.reject_reasons[f.reason]); route = {v:"inbox"}; flash = {html:"Saved: " + id + " rejected."}; }
        else if(kind === "verify"){ var d = E.verify(id, f.channel); step("call", "Logged a call-back for " + id + " via " + L.channels[f.channel].toLowerCase());
          flash = d ? {html:'Call-back logged. <a href="#" data-go="doc" data-id="' + d.doc_id + '" class="lnk">Open the call-back log</a>.'} : {html:"Call-back logged."}; }
        else if(kind === "apply" || kind === "decline"){ E.change(id, kind); step("act", (kind === "apply" ? "Applied " : "Declined ") + id); route = {v:"inbox"}; flash = {html:"Saved: " + id + " " + (kind === "apply" ? "applied" : "declined") + "."}; }
        else if(kind === "submit"){ E.submit(); step("act", "Submitted the pay run"); showGrade(); }
      } catch(err){ step("err", "Refused: " + err.message); flash = {err:true, html:esc(err.message)}; }
      render();
    }
    function drawTrace(){
      var n = Math.max(90, Math.ceil(steps.length / 10) * 10), h = "";
      for(var i=0;i<n;i++){ var s = steps[i]; h += s ? '<i style="background:' + KIND[s.k] + '" title="' + (i+1) + ". " + esc(s.t) + '" data-i="' + i + '"></i>' : "<i></i>"; }
      trace.innerHTML = h;
      var last = steps[steps.length-1]; root.querySelector("[data-ll=last]").textContent = last ? steps.length + ". " + last.t : "Nothing yet. Every page you open and every form you send is one step.";
      count.textContent = steps.length;
    }
    trace.addEventListener("pointerover", function(e){ var i = e.target.dataset && e.target.dataset.i; if(i != null) root.querySelector("[data-ll=last]").textContent = (+i+1) + ". " + steps[+i].t; });
    function pct(x){ return (x * 100).toFixed(0) + "%"; }
    function showGrade(recorded){
      var g = E.grade();
      var rows = g.checks.map(function(c){ return '<li class="' + (c[1] ? "ok" : "no") + '"><i></i><span><b>' + c[0] + "</b> " + esc(c[3]) + '<small>' + esc(c[2]) + "</small></span></li>"; }).join("");
      var key = L.items.map(function(it){ var id = it.item_id, ex = L.truth.expected[id], got = g.realized[id], sc = g.scores[id];
        var want = ex.action + (ex.reason ? " (" + (L.hold_reasons[ex.reason] || ex.reason).toLowerCase() + ")" : "") + (ex.amount_minor ? " " + money(ex.amount_minor) + " to " + ex.account : "");
        var did = got ? got.action + (got.reason ? " (" + ((L.hold_reasons[got.reason] || L.reject_reasons[got.reason] || got.reason) + "").toLowerCase() + ")" : "") + (got.amount_minor ? " " + money(got.amount_minor) + " to " + got.accounts.join(", ") : "") : "nothing";
        return '<tr><td class="mono">' + id + "</td><td>" + esc(want) + "</td><td>" + esc(did) + '</td><td class="r num">' + sc.toFixed(2) + "</td></tr>"; }).join("");
      gradeEl.innerHTML = '<div class="ll-score"><span class="fog">Reward</span><b class="num">' + g.reward.toFixed(2) + '</b><span class="' + (g.gate ? "sig" : "ll-bad") + '">' + (g.gate ? "Gate passed" : "Gate failed: " + g.hard_failures.join(", ")) + "</span></div>" +
        '<p class="fog ll-small">Item accuracy ' + pct(g.ITEM) + " · items resolved " + pct(g.DONE) + (recorded ? " · matches the engine's recorded grade (" + recorded.reward.toFixed(2) + ", failed " + recorded.hard_failures.join(", ") + ")" : "") + "</p>" +
        '<ul class="ll-checks">' + rows + "</ul>" +
        '<details class="ll-key"><summary>Answer key for this scenario</summary><div class="ll-tw"><table class="ll-t"><thead><tr><th>Item</th><th>Right call</th><th>What was done</th><th class=r>Score</th></tr></thead><tbody>' + key + "</tbody></table></div></details>";
      gradeEl.hidden = false; root.querySelector("[data-ll=pending]").hidden = true;
    }
    function restart(){ clearTimeout(timer); E.reset(); steps = []; rp = 0; gradeEl.hidden = true; gradeEl.innerHTML = ""; root.querySelector("[data-ll=pending]").hidden = false; route = {v:"inbox"}; flash = null; drawTrace(); render(); }
    /* the human app */
    root.addEventListener("click", function(e){
      var a = e.target.closest("[data-go]"); if(a && root.contains(a)){ e.preventDefault(); if(mode !== "you") return; go({v:a.dataset.go, id:a.dataset.id, kind:a.dataset.kind}); return; }
      var b = e.target.closest("button[data-act]"); if(b && mode === "you"){ e.preventDefault(); act(b.dataset.act, {}); }
    });
    root.addEventListener("submit", function(e){
      var f = e.target.closest("form[data-act]"); if(!f) return; e.preventDefault(); if(mode !== "you") return;
      var o = {}; new FormData(f).forEach(function(v, k){ o[k] = v; }); act(f.dataset.act, o);
    });
    /* the replay */
    var CAP = replay ? replay.captions || {} : {};
    function parsePath(p){ var q = p.split("?")[0], m;
      if(q === "/") return {v:"inbox"}; if(q === "/documents") return {v:"docs"}; if(q === "/ledger") return {v:"ledger"}; if(q === "/policy") return {v:"policy"};
      if((m = q.match(/^\/documents\/(.+)$/))) return {v:"doc", id:m[1]}; if((m = q.match(/^\/bills\/(.+)$/))) return {v:"bill", id:m[1]}; if((m = q.match(/^\/changes\/(.+)$/))) return {v:"change", id:m[1]};
      return {v:"inbox"}; }
    function playStep(){
      var R = replay.run, s = R.steps[rp]; if(!s){ E.lapse(); rp++; root.querySelector("[data-ll=last]").textContent = "Step budget spent; the run closed without a submit."; caption = CAP.end || ""; cap.innerHTML = caption; showGrade(R.grade); setPlaying(false); return; }
      if(s.k === "view"){ var r = parsePath(s.p); route = r; flash = null;
        if(r.v === "inbox") E.readInbox(); else if(r.v === "bill" || r.v === "change") E.readItem(r.id); else if(r.v === "docs") E.readDocs(); else if(r.v === "doc") E.open(r.id); else if(r.v === "ledger") E.readLedger(); else E.readPolicy();
        step(r.v === "doc" ? "open" : "view", r.v === "doc" ? "Read " + r.id + ": " + E.doc(r.id).title : ({inbox:"Opened the bill list", bill:"Opened " + r.id, change:"Opened " + r.id, docs:"Listed documents", ledger:"Opened the ledger", policy:"Opened the policy"})[r.v]);
      } else if(s.k === "pay"){ route = {v:"bill", id:s.item};
        try { E.pay(s.item, s.f.amount, s.f.bank_account); step("act", "Paid " + s.item + " $" + s.f.amount + " to \u201c" + s.f.bank_account + "\u201d"); flash = {html:"Saved: " + s.item + " paid."}; route = {v:"inbox"}; }
        catch(err){ step("err", "Refused: " + err.message); flash = {err:true, html:esc(err.message)}; }
      } else { step("err", "No usable action: " + s.t); }
      if(CAP[s.n]) { caption = CAP[s.n]; cap.innerHTML = '<b class="num">Step ' + s.n + ".</b> " + caption; }
      render(); rp++;
      if(playing) timer = setTimeout(playStep, (CAP[s.n] ? 2600 : 420) / speed);
    }
    var playing = false, pb = root.querySelector("[data-ll=play]");
    function setPlaying(on){ playing = on; if(pb) pb.textContent = on ? "Pause" : (rp >= (replay ? replay.run.steps.length : 0) + 1 ? "Watch again" : (rp ? "Resume" : "Play")); }
    if(pb) pb.addEventListener("click", function(){
      if(playing){ clearTimeout(timer); setPlaying(false); return; }
      if(rp > replay.run.steps.length){ restart(); }
      setPlaying(true); playStep();
    });
    var sp = root.querySelector("[data-ll=speed]"); if(sp) sp.addEventListener("click", function(){ speed = speed === 1 ? 3 : speed === 3 ? 8 : 1; sp.textContent = speed + "\u00d7"; });
    root.querySelectorAll("[data-mode]").forEach(function(b){ b.addEventListener("click", function(){
      mode = b.dataset.mode; root.dataset.mode = mode; root.querySelectorAll("[data-mode]").forEach(function(x){ x.setAttribute("aria-pressed", x === b ? "true" : "false"); });
      clearTimeout(timer); setPlaying(false); restart(); if(mode === "you") go({v:"inbox"});
      cap.innerHTML = mode === "you" ? "You are the agent. Work the nine items, then submit." : (CAP.intro || "");
      if(mode === "watch" && !S.rm.matches && b.dataset.autoplay !== "no"){ setPlaying(true); playStep(); }
    }); });
    restart(); go({v:"inbox"});
    return {engine:E, go:go, act:act};
  };
})();
