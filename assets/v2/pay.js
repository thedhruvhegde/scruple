/* The payment rule from engine/sdk/typescript/src/pay, compiled by site-src/export_network.py. Do not edit. */
(function(){
var made = {};
function define(name, needs, make){ var out = made[name] = {}; make.apply(null, needs.map(function(n){ return n === "require" ? null : n === "exports" ? out : made[n]; })); }
define("types", ["require", "exports"], function (require, exports) {
    "use strict";
    Object.defineProperty(exports, "__esModule", { value: true });
    exports.PayError = void 0;
    class PayError extends Error {
        code;
        fix;
        status;
        name = "PayError";
        constructor(code, message, fix, status) {
            super(message);
            this.code = code;
            this.fix = fix;
            this.status = status;
        }
    }
    exports.PayError = PayError;
});
define("canon", ["require", "exports", "types"], function (require, exports, types_js_1) {
    "use strict";
    Object.defineProperty(exports, "__esModule", { value: true });
    exports.parse = parse;
    exports.byCodePoint = byCodePoint;
    exports.canonicalText = canonicalText;
    exports.canonical = canonical;
    exports.sha256 = sha256;
    exports.digest = digest;
    exports.paymentId = paymentId;
    exports.refuseCards = refuseCards;
    const TOKEN = /"[^"\\]*(?:\\.[^"\\]*)*"|-?\d[\d.eE+-]*/g;
    const RUN = /(?<!\d)\d(?:[ -]?\d){12,}(?!\d)/g;
    const HIDDEN = /[\u00ad\u200b-\u200f\u2060\ufeff]/g;
    const DATE = /(?<![0-9-])(?:19|20)[0-9]{2}-[01][0-9]-[0-3][0-9](?![0-9-])/g;
    const GAP = /(?<=\d{4})[\s./\u2010-\u2015\u2212-]{1,3}(?=\d{3})/g;
    function parse(text, fractions = false) {
        JSON.parse(text);
        const marked = text.replace(TOKEN, (t) => (t[0] === '"' ? `"s${t.slice(1)}` : `"n${t}"`));
        const read = (x) => {
            if (typeof x === "string")
                return x[0] === "s" ? x.slice(1) : number(x.slice(1));
            if (Array.isArray(x))
                return x.map(read);
            if (x === null || typeof x !== "object")
                return x;
            return Object.fromEntries(Object.entries(x).map(([k, v]) => [k.slice(1), read(v)]));
        };
        const number = (digits) => {
            const n = Number(digits);
            if (/[.eE]/.test(digits)) {
                if (fractions)
                    return n;
                throw new TypeError("fractions have no canonical form here; use whole minor units");
            }
            return Number.isSafeInteger(n) ? n : BigInt(digits);
        };
        return read(JSON.parse(marked));
    }
    function byCodePoint(a, b) {
        for (let i = 0; i < a.length && i < b.length; i++) {
            const [x, y] = [a.charCodeAt(i), b.charCodeAt(i)];
            if (x === y)
                continue;
            const [pairX, pairY] = [x >> 11 === 0x1b, y >> 11 === 0x1b];
            return pairX === pairY ? x - y : pairX ? 1 : -1;
        }
        return a.length - b.length;
    }
    function canonicalText(x) {
        if (typeof x === "string") {
            if (/\p{Surrogate}/u.test(x))
                throw new TypeError("this text is not valid Unicode");
            return JSON.stringify(x);
        }
        if (x === null || typeof x === "boolean" || typeof x === "bigint")
            return String(x);
        if (typeof x === "number") {
            if (Number.isSafeInteger(x))
                return String(x);
            throw new TypeError("use whole numbers, and a bigint or `parse` for those past 2^53");
        }
        if (Array.isArray(x))
            return `[${Array.from(x, canonicalText).join(",")}]`;
        if (typeof x === "object" && [Object.prototype, null].includes(Object.getPrototypeOf(x))) {
            const entries = Object.entries(x).filter(([, v]) => v !== undefined);
            entries.sort(([a], [b]) => byCodePoint(a, b));
            return `{${entries.map(([k, v]) => `${canonicalText(k)}:${canonicalText(v)}`).join(",")}}`;
        }
        throw new TypeError(`no canonical form for ${typeof x}`);
    }
    function canonical(x) {
        return new TextEncoder().encode(canonicalText(x));
    }
    async function sha256(bytes) {
        return new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
    }
    async function digest(x) {
        return Array.from(await sha256(canonical(x)), (b) => b.toString(16).padStart(2, "0")).join("");
    }
    async function paymentId(mandate, payee, reference, part = null) {
        return `pay_${(await digest([mandate, payee, reference, part])).slice(0, 32)}`;
    }
    function refuseCards(x) {
        if (typeof x === "string" ? cardIn(x) : isNumber(x) && x >= 4e12 && x < 7e18 && card(`${x}`)) {
            throw new types_js_1.PayError("card_number", "Never send a card number; use the rail's reference");
        }
        if (typeof x === "object" && x !== null) {
            for (const [k, v] of Object.entries(x)) {
                refuseCards(k);
                refuseCards(v);
            }
        }
    }
    const isNumber = (x) => typeof x === "number" || typeof x === "bigint";
    function cardIn(raw) {
        const text = raw.normalize("NFKC").replace(HIDDEN, "").replace(DATE, ";").replace(GAP, " ");
        for (const { 0: run, index } of text.matchAll(RUN)) {
            const end = index + run.length;
            const before = text.slice(Math.max(index - 64, 0), index).split(/[^0-9A-Za-z]/).at(-1);
            const after = text.slice(end, end + 64).split(/[^0-9A-Za-z]/)[0];
            if (/[0-9]/.test(before + after) || iban(before + run + after))
                continue;
            const groups = run.split(/[ -]/);
            for (let i = 0; i < groups.length; i++) {
                let digits = "";
                for (let n = i; n < groups.length && digits.length < 20; n++) {
                    digits += groups[n];
                    if (card(digits))
                        return true;
                }
            }
        }
        return false;
    }
    function card(digits) {
        if (!/^[2-6]\d{12,18}$/.test(digits))
            return false;
        const sum = [...digits].reverse().reduce((total, d, i) => {
            const n = Number(d) * (1 + (i % 2));
            return total + (n > 9 ? n - 9 : n);
        }, 0);
        return sum % 10 === 0;
    }
    function iban(text) {
        const n = text.replace(/[ -]/g, "");
        if (!/^[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}$/.test(n))
            return false;
        const digits = [...(n.slice(4) + n.slice(0, 4))].map((c) => parseInt(c, 36)).join("");
        return BigInt(digits) % 97n === 1n;
    }
});
define("decide", ["require", "exports", "canon", "types"], function (require, exports, canon_js_1, types_js_2) {
    "use strict";
    Object.defineProperty(exports, "__esModule", { value: true });
    exports.fullIntent = fullIntent;
    exports.intentDigest = intentDigest;
    exports.decide = decide;
    exports.reasons = reasons;
    const OWNER = ["principal", "policy"];
    const RECORD = [...OWNER, "record"];
    const KNOWN = [...RECORD, "bank"];
    const AUTHORITY = new Map([
        ...["agent", "plan", "extras", "method", "rail", "category"].map((f) => [f, OWNER]),
        ...["item", "quantity", "owed"].map((f) => [f, RECORD]),
        ["approval", ["principal"]],
        ["account", ["record"]],
        ["already_paid", ["bank", "record"]],
    ]);
    const COMPUTED = new Set([
        "id", "agent", "mandate", "amount", "amount_minor", "currency", "payee", "account", "rail",
        "method", "purpose", "reference", "lines", "item", "quantity", "plan", "extras", "category",
        "made_at", "owed",
    ]);
    const CONFIRM = ["is", "in", "at_most"];
    const TTL_MS = 10 * 60 * 1000;
    const INTENT = {
        rail: "card", purpose: "", lines: [], plan: "once", extras: [], made_at: 0, facts: {},
    };
    const LINE = { quantity: 1, text: "" };
    const TERM = { ref: "", text: "" };
    const POLICY = {
        id: "default",
        version: 1,
        required: ["amount", "payee"],
        required_by_rail: {
            ...Object.fromEntries(["ach", "rtp", "fednow", "wire", "sepa", "stablecoin"].map((rail) => [rail, ["account"]])),
            card: [], wallet: [], credit_line: [],
        },
        hold_on: [
            "approval", "payments", "reference", "records",
            "account_change", "similar_name", "shared_account",
        ],
        on_missing: "hold",
    };
    function fill(name, given, defaults, required = [], optional = []) {
        const set = Object.fromEntries(Object.entries(given).filter(([, v]) => v != null));
        const known = new Set([...required, ...optional, ...Object.keys(defaults)]);
        const unknown = Object.keys(given).filter((k) => !known.has(k));
        const absent = required.filter((k) => !Object.hasOwn(set, k));
        if (unknown.length > 0) {
            throw new types_js_2.PayError("bad_input", `${name} has unknown fields: ${unknown.join(", ")}`);
        }
        if (absent.length > 0)
            throw new types_js_2.PayError("bad_input", `${name} needs ${absent.join(", ")}`);
        return { ...defaults, ...set };
    }
    function fullIntent(intent) {
        const full = fill("intent", intent, INTENT, ["id", "agent", "mandate", "amount_minor", "currency", "payee"], ["account", "method", "reference", "category", "scale"]);
        const said = Object.keys(full.facts).filter((k) => COMPUTED.has(k));
        if (said.length > 0) {
            throw new types_js_2.PayError("reserved_fact", `Set ${said.sort().join(", ")} on the payment itself, not in facts`);
        }
        const lines = full.lines.map((x) => fill("line", x, LINE, ["item"], ["unit_minor"]));
        if (lines.some((x) => x.quantity < 1)) {
            throw new types_js_2.PayError("bad_line", "Each line needs a quantity of at least 1");
        }
        if (full.scale !== undefined && !(full.scale >= 0 && full.scale <= 30)) {
            throw new types_js_2.PayError("bad_scale", "An amount has between 0 and 30 decimals");
        }
        return { ...full, lines };
    }
    async function intentDigest(intent) {
        return (0, canon_js_1.digest)({ ...fullIntent(intent), made_at: 0, purpose: "" });
    }
    function values(i) {
        const v = new Map([
            ["amount", i.amount_minor],
            ["currency", i.currency],
            ["payee", i.payee],
            ["rail", i.rail],
            ["plan", i.plan],
            ["extras", [...i.extras].sort(canon_js_1.byCodePoint)],
            ["agent", i.agent],
            ["made_at", i.made_at],
            ["owed", i.amount_minor],
            ...Object.entries(i.facts),
        ]);
        for (const name of ["account", "method", "reference", "category"]) {
            if (i[name] !== undefined)
                v.set(name, i[name]);
        }
        const lines = i.lines;
        if (lines.length > 0) {
            const items = [...new Set(lines.map((x) => x.item))].sort(canon_js_1.byCodePoint);
            v.set("item", items.length > 1 ? items : items[0]);
            v.set("quantity", lines.reduce((sum, x) => sum + x.quantity, 0));
        }
        return v;
    }
    const isList = (x) => Array.isArray(x);
    const isInt = (x) => typeof x !== "string" && !isList(x);
    function same(a, b) {
        if (isList(a) && isList(b))
            return a.length === b.length && a.every((x, i) => x === b[i]);
        return isInt(a) && isInt(b) ? BigInt(a) === BigInt(b) : a === b;
    }
    function holds(t, actual) {
        const want = t.value;
        switch (t.relation) {
            case "is":
                return (typeof actual === "boolean") === (typeof want === "boolean") && same(actual, want);
            case "is_not":
                return !same(actual, want);
            case "in":
                return isList(want) && want.some((x) => same(x, actual));
            case "not_in":
                return isList(want) && !want.some((x) => same(x, actual));
            case "at_most":
                return isInt(actual) && isInt(want) && actual <= want;
            case "at_least":
                return isInt(actual) && isInt(want) && actual >= want;
            case "deny":
                return false;
            default:
                throw new types_js_2.PayError("bad_input", `unknown relation ${String(t.relation)}`);
        }
    }
    function show(x) {
        if (x === undefined)
            return "None";
        if (typeof x === "boolean")
            return x ? "True" : "False";
        if (!isList(x))
            return String(x);
        return `(${x.map(repr).join(", ")}${x.length === 1 ? "," : ""})`;
    }
    function repr(s) {
        const quote = s.includes("'") && !s.includes('"') ? '"' : "'";
        const short = { "\n": "\\n", "\r": "\\r", "\t": "\\t", "\\": "\\\\" };
        const one = (c) => {
            if (c === quote)
                return `\\${c}`;
            if (short[c] !== undefined)
                return short[c];
            if (c === " " || !/[\p{C}\p{Z}]/u.test(c))
                return c;
            const code = c.codePointAt(0);
            const [mark, width] = code < 0x100 ? ["x", 2] : code < 0x10000 ? ["u", 4] : ["U", 8];
            return `\\${mark}${code.toString(16).padStart(width, "0")}`;
        };
        return quote + Array.from(s, one).join("") + quote;
    }
    const words = (name) => name.replaceAll("_", " ");
    function mask(account) {
        const signs = Array.from(account);
        return signs.length > 6 ? `****${signs.slice(-4).join("")}` : "****";
    }
    function say(t, actual) {
        const text = t.text ||
            `${words(t.about)} is ${show(actual)}; ${t.source} says ${words(t.relation)} ${show(t.value)}`;
        if (t.about !== "account")
            return text;
        const named = [actual, ...(isList(t.value) ? t.value : [t.value])];
        const size = (x) => Array.from(x).length;
        return [...new Set(named)]
            .filter((x) => typeof x === "string" && x !== "")
            .sort((a, b) => size(b) - size(a))
            .reduce((said, x) => said.replaceAll(x, () => mask(x)), text);
    }
    const who = (t) => `${t.source} ${t.ref}`.trim();
    async function decide(given, terms, options) {
        const { now, ttlMs = TTL_MS } = options;
        const intent = fullIntent(given);
        const policy = fill("policy", options.policy ?? {}, POLICY);
        const waived = new Set(options.waived);
        const facts = values(intent);
        const findings = [];
        const vouched = new Set();
        const exact = new Set();
        const stops = new Set();
        const holding = new Set();
        let ceiling;
        const note = (about, result, t, text = "", key = "") => {
            const source = t ? { source: t.source } : {};
            findings.push({ about, result, ...source, ref: t?.ref ?? "", text, key });
        };
        const bad = async (about, result, t, text, stop) => {
            const other = result === "conflict" ? split.get(about) : null;
            const key = (await (0, canon_js_1.digest)([about, result, t ?? null, other])).slice(0, 16);
            const lifted = !stop && waived.has(key);
            if (!lifted)
                (stop ? stops : holding).add(about);
            note(about, lifted ? "waived" : result, t, text, key);
        };
        const fits = (t) => {
            const x = facts.get(t.about);
            if (x === undefined)
                return false;
            return (t.about === "item" && isList(x) ? x : [x]).every((v) => holds(t, v));
        };
        const may = (t) => (AUTHORITY.get(t.about) ?? KNOWN).includes(t.source);
        const all = Array.from(terms, (raw) => fill("term", raw, TERM, ["about", "relation", "value", "source"]));
        const split = new Map();
        for (const { about } of all) {
            const said = all.filter((t) => t.about === about && t.relation === "is" && may(t));
            if (said.some((t) => !same(t.value, said[0].value)) && said.some(fits)) {
                split.set(about, said[0]);
            }
        }
        for (const t of all) {
            const { about, relation, value } = t;
            const actual = facts.get(about);
            if (!may(t)) {
                note(about, "ignored", t, say(t, actual));
                continue;
            }
            const other = relation === "is" ? split.get(about) : undefined;
            if (other !== undefined) {
                if (!same(other.value, value)) {
                    const text = `${who(other)} and ${who(t)} disagree about the ${words(about)}`;
                    await bad(about, "conflict", t, text, false);
                }
                continue;
            }
            if (CONFIRM.includes(relation))
                vouched.add(about);
            if ((about === "amount" || about === "owed") && ["is", "at_most", "deny"].includes(relation)) {
                const most = relation === "deny" ? 0 : value;
                if (isInt(most) && (ceiling === undefined || most < ceiling))
                    ceiling = most;
            }
            if (actual === undefined && relation !== "deny") {
                await bad(about, "missing", t, `The payment does not say its ${words(about)}`, false);
            }
            else if (fits(t)) {
                note(about, "ok", t);
                if (relation === "is" || (about === "owed" && same(actual, value)))
                    exact.add(about);
            }
            else {
                await bad(about, "fail", t, say(t, actual), !policy.hold_on.includes(about));
            }
        }
        const clear = ["ok", "ignored"];
        const notSure = new Set(findings.filter((f) => !clear.includes(f.result)).map((f) => f.about));
        const byRail = policy.required_by_rail;
        const onRail = Object.hasOwn(byRail, intent.rail) ? byRail[intent.rail] : ["account"];
        const named = intent.account === undefined ? [] : ["account"];
        for (const about of new Set([...policy.required, ...onRail, ...named])) {
            if (vouched.has(about) || notSure.has(about) || policy.on_missing === "approve")
                continue;
            const text = `No trusted source confirms the ${words(about)}`;
            await bad(about, "missing", undefined, text, policy.on_missing === "stop");
        }
        const intent_digest = await intentDigest(intent);
        const sure = (names) => [...new Set(names)].filter((n) => !notSure.has(n)).sort(canon_js_1.byCodePoint);
        const onlyAmount = stops.size > 0 && holding.size === 0 && [...stops].every((s) => s === "amount" || s === "owed");
        return {
            id: `dec_${(await (0, canon_js_1.digest)([intent_digest, findings, policy, now])).slice(0, 24)}`,
            intent: intent.id,
            intent_digest,
            verdict: stops.size > 0 ? "stop" : holding.size > 0 ? "hold" : "approve",
            findings,
            covered: sure(vouched),
            confirmed: sure(exact),
            policy: `${policy.id}@${policy.version}`,
            decided_at: now,
            expires_at: now + ttlMs,
            ...(onlyAmount && ceiling ? { suggested_minor: ceiling } : {}),
        };
    }
    function reasons(decision) {
        return decision.findings
            .filter((f) => ["fail", "conflict", "missing"].includes(f.result))
            .map((f) => f.text);
    }
});
define("receipt", ["require", "exports", "canon"], function (require, exports, canon_js_2) {
    "use strict";
    Object.defineProperty(exports, "__esModule", { value: true });
    exports.thumbprint = thumbprint;
    exports.verifyReceipt = verifyReceipt;
    const encode = (b) => btoa(String.fromCharCode(...b)).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
    function decode(s) {
        if (!/^[\w-]*$/.test(s))
            throw new TypeError("not base64url");
        const text = atob(s.replaceAll("-", "+").replaceAll("_", "/"));
        return Uint8Array.from(text, (c) => c.charCodeAt(0));
    }
    async function thumbprint(publicKey) {
        return encode(await (0, canon_js_2.sha256)((0, canon_js_2.canonical)({ crv: "Ed25519", kty: "OKP", x: publicKey })));
    }
    async function verifyReceipt(receipt, publicKey) {
        let key, signature, body;
        try {
            const r = (typeof receipt === "string" ? (0, canon_js_2.parse)(receipt) : receipt);
            if (r.kid !== (await thumbprint(publicKey)))
                return false;
            [key, signature, body] = [decode(publicKey), decode(r.signature), (0, canon_js_2.canonical)(r.body)];
        }
        catch {
            return false;
        }
        if (key.length !== 32 || signature.length !== 64)
            return false;
        const imported = await crypto.subtle.importKey("raw", key, "Ed25519", false, ["verify"]);
        return crypto.subtle.verify("Ed25519", imported, signature, body);
    }
});
window.ScrumplePay = Object.assign({}, made.types, made.canon, made.decide, made.receipt);
})();
