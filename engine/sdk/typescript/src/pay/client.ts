/** An HTTP client for the authorization network. */

import { canonicalText, parse, refuseCards } from "./canon.js";
import { fullIntent, intentDigest, reasons } from "./decide.js";
import { verifyReceipt } from "./receipt.js";
import { PayError, type Decision, type Intent, type Outcome, type Receipt, type Term } from "./types.js";

export interface HttpOptions {
  fetch?: typeof fetch;
  timeoutMs?: number;
}

/** The network's answer. Pay only when `status` is "approved" and `fresh` is true. */
export interface Authorization {
  id: string;
  status: "approved" | "held" | "stopped";
  /** True once per payment. False means the money may already have been sent. */
  fresh: boolean;
  /** Why it is held or stopped, in sentences for a person. */
  reasons: string[];
  decision?: Decision;
  receipt?: Receipt;
  hold?: { id: string } & Record<string, unknown>;
  /** Set when no decision was made: the network was unreachable or its answer was unusable. */
  code?: string;
}

/** JSON over HTTP with a key. Reaches the sandbox's world too: an agent key opens `/v1/*` and a
 * control key `/control/*`. */
export class Http {
  readonly #base: string;
  readonly #key: string;
  readonly #fetch: typeof fetch;
  readonly #timeoutMs: number;

  constructor(url: string, key: string, options: HttpOptions = {}) {
    const { protocol, hostname } = new URL(url);
    const here = /^(localhost|127(\.\d+){3}|\[::1\])$/.test(hostname);
    if (protocol !== "https:" && !(protocol === "http:" && here)) {
      throw new PayError("not_https", "Use https, or anyone on the way can read the key");
    }
    this.#base = url.replace(/\/+$/, "");
    this.#key = key;
    this.#fetch = options.fetch ?? ((input, init) => fetch(input, init));
    this.#timeoutMs = options.timeoutMs ?? 10_000;
  }

  async send(method: string, path: string, body?: unknown): Promise<unknown> {
    const init: RequestInit = {
      method,
      headers: { authorization: `Bearer ${this.#key}`, "content-type": "application/json" },
      redirect: "error",
      signal: AbortSignal.timeout(this.#timeoutMs),
      ...(body === undefined ? {} : { body: canonicalText(body) }),
    };
    let status: number, ok: boolean, text: string;
    try {
      const r = await this.#fetch(this.#base + path, init);
      [status, ok, text] = [r.status, r.ok, await r.text()];
    } catch {
      throw new PayError("unreachable", `No answer from ${this.#base}`);
    }
    let data: unknown;
    try {
      data = parse(text || "null", true);
    } catch {
      throw new PayError("bad_answer", `${this.#base} did not answer with JSON`, undefined, status);
    }
    if (ok) return data;
    const { error, detail } = (data ?? {}) as { error?: Partial<PayError>; detail?: unknown };
    const message = error?.message ?? (typeof detail === "string" ? detail : `HTTP ${status}`);
    throw new PayError(error?.code ?? `http_${status}`, message, error?.fix, status);
  }
}

const seg = encodeURIComponent;

export class Network {
  readonly #http: Http;

  constructor(url: string, key: string, options?: HttpOptions) {
    this.#http = new Http(url, key, options);
  }

  /** Ask before paying. An unreachable or confused network is a hold, never an approval. A
   * request the network refuses (bad key, bad input) throws. `terms` may only carry what the
   * agent, a message or the payee said. */
  async authorize(intent: Intent, terms: readonly Term[] = []): Promise<Authorization> {
    const full = fullIntent(intent);
    refuseCards([full, terms]);
    const held = (code: string, why: string): Authorization => ({
      id: full.id, status: "held", fresh: false, code, reasons: [why],
    }); // prettier-ignore
    let a: Partial<Authorization>;
    try {
      const body = terms.length > 0 ? { intent: full, terms } : { intent: full };
      a = (await this.#http.send("POST", "/v1/authorizations", body)) as typeof a;
    } catch (e) {
      if (!(e instanceof PayError)) throw e;
      const answered = e.status !== undefined && e.status < 500 && e.status !== 429;
      if (answered && e.code !== "bad_answer") throw e;
      return held(e.code, `The payment could not be checked: ${e.message}`);
    }
    const d = a?.decision;
    const verdict = { approved: "approve", held: "hold", stopped: "stop" }[a?.status ?? "held"];
    if (!a?.id || !d || d.verdict !== verdict || d.intent_digest !== (await intentDigest(full))) {
      return held("bad_answer", "The network's answer does not match this payment");
    }
    return { ...(a as Authorization), fresh: a.fresh === true, reasons: reasons(d) };
  }

  /** Report what the payment provider said happened. */
  outcome(id: string, outcome: Outcome): Promise<unknown> {
    return this.#http.send("POST", `/v1/authorizations/${seg(id)}/outcome`, outcome);
  }

  /** Say that an approved payment was never sent. */
  void(id: string): Promise<unknown> {
    return this.#http.send("POST", `/v1/authorizations/${seg(id)}/void`);
  }

  holds(): Promise<unknown> {
    return this.#http.send("GET", "/v1/holds");
  }

  /** Needs a person's own key. The agent's key is refused. */
  approve(id: string, body: { facts?: string[]; note?: string } = {}): Promise<unknown> {
    return this.#http.send("POST", `/v1/holds/${seg(id)}/approve`, body);
  }

  reject(id: string, body: { note?: string } = {}): Promise<unknown> {
    return this.#http.send("POST", `/v1/holds/${seg(id)}/reject`, body);
  }

  /** Check a receipt here, with the key the network publishes for it. */
  async verify(receipt: Receipt): Promise<boolean> {
    const jwks = (await this.#http.send("GET", "/.well-known/jwks.json")) as {
      keys: { kid: string; x: string }[];
    };
    const key = jwks.keys.find((k) => k.kid === receipt.kid);
    return key !== undefined && verifyReceipt(receipt, key.x);
  }
}
