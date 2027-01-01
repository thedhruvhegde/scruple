/** Runs the golden vectors. The same code runs in Node and in a browser page. */

import { canonicalText, digest, parse, refuseCards } from "../src/pay/canon.js";
import { decide, verifyReceipt, type Decision } from "../src/pay/index.js";

interface Vectors {
  canonical: {
    accepted: { name: string; json: string; canonical: string; digest: string }[];
    refused: { name: string; json: string }[];
    cards: { text: string; card: boolean }[];
  };
  decide: { cases: { name: string; given: string; decision?: Decision; digest?: string }[] };
  receipts: { public: string; cases: { name: string; receipt: string; valid: boolean }[] };
}

/** What differs from Python, one sentence each, and how many cases were checked.
 * Takes the text of each file, because `JSON.parse` would round the large amounts in them. */
export async function check(
  files: Record<string, string>,
): Promise<{ checked: number; wrong: string[] }> {
  const read = Object.entries(files).map(([name, text]) => [name, parse(text)]);
  const v = Object.fromEntries(read) as Vectors;
  const wrong: string[] = [];
  let checked = 0;
  const expect = (name: string, got: unknown, want: unknown): void => {
    checked += 1;
    if (got !== want) wrong.push(`${name}: got ${String(got)}, want ${String(want)}`);
  };
  for (const c of v.canonical.accepted) {
    expect(c.name, canonicalText(parse(c.json)), c.canonical);
    expect(`${c.name}, digest`, await digest(parse(c.json)), c.digest);
  }
  const refuses = (run: () => unknown): boolean => {
    try {
      run();
      return false;
    } catch {
      return true;
    }
  };
  for (const c of v.canonical.refused) {
    expect(c.name, refuses(() => canonicalText(parse(c.json))), true);
  }
  for (const c of v.canonical.cards) expect(c.text, refuses(() => refuseCards(c.text)), c.card);
  for (const c of v.decide.cases) {
    const { intent, terms, ...options } = parse(c.given) as any;
    const got = await decide(intent, terms, options);
    if (c.decision) expect(c.name, canonicalText(got), canonicalText(c.decision));
    else expect(c.name, await digest(got), c.digest);
  }
  for (const c of v.receipts.cases) {
    expect(c.name, await verifyReceipt(c.receipt, v.receipts.public), c.valid);
  }
  return { checked, wrong: wrong.slice(0, 3) }; // enough to see what changed
}
