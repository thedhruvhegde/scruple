/** Check a signed receipt in a browser or in Node, with the public key and nothing else. */

import { canonical, parse, sha256 } from "./canon.js";
import type { Receipt } from "./types.js";

const encode = (b: Uint8Array): string =>
  btoa(String.fromCharCode(...b)).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");

function decode(s: string): Uint8Array<ArrayBuffer> {
  if (!/^[\w-]*$/.test(s)) throw new TypeError("not base64url");
  const text = atob(s.replaceAll("-", "+").replaceAll("_", "/"));
  return Uint8Array.from(text, (c) => c.charCodeAt(0));
}

/** The name of a public key (RFC 7638), as a receipt's `kid` and a JWKS use it. */
export async function thumbprint(publicKey: string): Promise<string> {
  return encode(await sha256(canonical({ crv: "Ed25519", kty: "OKP", x: publicKey })));
}

/** Whether this key signed exactly this receipt. Pass the receipt's JSON text, not the result
 * of `JSON.parse`, if it may hold numbers past 2^53. False for anything malformed. An error
 * means this browser has no Ed25519, which says nothing about the receipt. */
export async function verifyReceipt(
  receipt: Receipt | string,
  publicKey: string,
): Promise<boolean> {
  let key: Uint8Array<ArrayBuffer>, signature: Uint8Array<ArrayBuffer>, body: typeof key;
  try {
    const r = (typeof receipt === "string" ? parse(receipt) : receipt) as Receipt;
    if (r.kid !== (await thumbprint(publicKey))) return false;
    [key, signature, body] = [decode(publicKey), decode(r.signature), canonical(r.body)];
  } catch {
    return false;
  }
  if (key.length !== 32 || signature.length !== 64) return false;
  const imported = await crypto.subtle.importKey("raw", key, "Ed25519", false, ["verify"]);
  return crypto.subtle.verify("Ed25519", imported, signature, body);
}
