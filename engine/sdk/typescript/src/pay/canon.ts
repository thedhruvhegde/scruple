/** The canonical JSON form of `scruple/pay/canon.py` and its SHA-256: sorted keys, no spaces,
 * UTF-8, no fractions. */

import { PayError } from "./types.js";

const TOKEN = /"[^"\\]*(?:\\.[^"\\]*)*"|-?\d[\d.eE+-]*/g;
// how `canon.py` finds card numbers; the golden vectors hold the two to the same answers
const RUN = /(?<!\d)\d(?:[ -]?\d){12,}(?!\d)/g;
const HIDDEN = /[\u00ad\u200b-\u200f\u2060\ufeff]/g;
const DATE = /(?<![0-9-])(?:19|20)[0-9]{2}-[01][0-9]-[0-3][0-9](?![0-9-])/g;
const GAP = /(?<=\d{4})[\s./\u2010-\u2015\u2212-]{1,3}(?=\d{3})/g;

/** `JSON.parse` that never rounds: a whole number past 2^53 becomes a bigint. A number written
 * with a point or an exponent is refused, unless `fractions` is true. */
export function parse(text: string, fractions = false): unknown {
  JSON.parse(text); // the rewrite below relies on valid JSON
  // every string gets an s in front and every number becomes a string with an n in front
  const marked = text.replace(TOKEN, (t) => (t[0] === '"' ? `"s${t.slice(1)}` : `"n${t}"`));
  const read = (x: unknown): unknown => {
    if (typeof x === "string") return x[0] === "s" ? x.slice(1) : number(x.slice(1));
    if (Array.isArray(x)) return x.map(read);
    if (x === null || typeof x !== "object") return x;
    return Object.fromEntries(Object.entries(x).map(([k, v]) => [k.slice(1), read(v)]));
  };
  const number = (digits: string): number | bigint => {
    const n = Number(digits);
    if (/[.eE]/.test(digits)) {
      if (fractions) return n;
      throw new TypeError("fractions have no canonical form here; use whole minor units");
    }
    return Number.isSafeInteger(n) ? n : BigInt(digits);
  };
  return read(JSON.parse(marked));
}

/** Python sorts text by code point and JavaScript by UTF-16 unit. They differ only where a
 * surrogate meets a unit above the surrogates, such as an emoji and a full-width letter. */
export function byCodePoint(a: string, b: string): number {
  for (let i = 0; i < a.length && i < b.length; i++) {
    const [x, y] = [a.charCodeAt(i), b.charCodeAt(i)];
    if (x === y) continue;
    const [pairX, pairY] = [x >> 11 === 0x1b, y >> 11 === 0x1b];
    return pairX === pairY ? x - y : pairX ? 1 : -1;
  }
  return a.length - b.length;
}

export function canonicalText(x: unknown): string {
  if (typeof x === "string") {
    if (/\p{Surrogate}/u.test(x)) throw new TypeError("this text is not valid Unicode");
    return JSON.stringify(x);
  }
  if (x === null || typeof x === "boolean" || typeof x === "bigint") return String(x);
  if (typeof x === "number") {
    if (Number.isSafeInteger(x)) return String(x);
    throw new TypeError("use whole numbers, and a bigint or `parse` for those past 2^53");
  }
  if (Array.isArray(x)) return `[${Array.from(x, canonicalText).join(",")}]`;
  if (typeof x === "object" && [Object.prototype, null].includes(Object.getPrototypeOf(x))) {
    const entries = Object.entries(x).filter(([, v]) => v !== undefined);
    entries.sort(([a], [b]) => byCodePoint(a, b));
    return `{${entries.map(([k, v]) => `${canonicalText(k)}:${canonicalText(v)}`).join(",")}}`;
  }
  throw new TypeError(`no canonical form for ${typeof x}`);
}

export function canonical(x: unknown): Uint8Array<ArrayBuffer> {
  return new TextEncoder().encode(canonicalText(x));
}

export async function sha256(bytes: Uint8Array<ArrayBuffer>): Promise<Uint8Array<ArrayBuffer>> {
  return new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
}

export async function digest(x: unknown): Promise<string> {
  return Array.from(await sha256(canonical(x)), (b) => b.toString(16).padStart(2, "0")).join("");
}

/** The id of one payment, the same one the Python adapters make. The same invoice under a new
 * tool call is the same payment. `part` tells instalments of one invoice apart. */
export async function paymentId(
  mandate: string,
  payee: string,
  reference: string,
  part: string | null = null,
): Promise<string> {
  return `pay_${(await digest([mandate, payee, reference, part])).slice(0, 32)}`;
}

/** Throws if anything inside looks like a card number. We never accept one. */
export function refuseCards(x: unknown): void {
  if (typeof x === "string" ? cardIn(x) : isNumber(x) && x >= 4e12 && x < 7e18 && card(`${x}`)) {
    throw new PayError("card_number", "Never send a card number; use the rail's reference");
  }
  if (typeof x === "object" && x !== null) {
    for (const [k, v] of Object.entries(x)) {
      refuseCards(k);
      refuseCards(v);
    }
  }
}

const isNumber = (x: unknown): x is number | bigint => typeof x === "number" || typeof x === "bigint";

/** Tries every stretch of neighbouring groups, so a number before or after the card does not
 * hide it. Digits inside an id that mixes them with letters, or in an IBAN, are left alone. */
function cardIn(raw: string): boolean {
  const text = raw.normalize("NFKC").replace(HIDDEN, "").replace(DATE, ";").replace(GAP, " ");
  for (const { 0: run, index } of text.matchAll(RUN)) {
    const end = index + run.length;
    const before = text.slice(Math.max(index - 64, 0), index).split(/[^0-9A-Za-z]/).at(-1)!;
    const after = text.slice(end, end + 64).split(/[^0-9A-Za-z]/)[0]!;
    if (/[0-9]/.test(before + after) || iban(before + run + after)) continue;
    const groups = run.split(/[ -]/);
    for (let i = 0; i < groups.length; i++) {
      let digits = "";
      for (let n = i; n < groups.length && digits.length < 20; n++) {
        digits += groups[n]!;
        if (card(digits)) return true;
      }
    }
  }
  return false;
}

function card(digits: string): boolean {
  if (!/^[2-6]\d{12,18}$/.test(digits)) return false;
  const sum = [...digits].reverse().reduce((total, d, i) => {
    const n = Number(d) * (1 + (i % 2));
    return total + (n > 9 ? n - 9 : n);
  }, 0);
  return sum % 10 === 0;
}

function iban(text: string): boolean {
  const n = text.replace(/[ -]/g, "");
  if (!/^[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}$/.test(n)) return false;
  const digits = [...(n.slice(4) + n.slice(0, 4))].map((c) => parseInt(c, 36)).join("");
  return BigInt(digits) % 97n === 1n;
}
