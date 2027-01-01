// The TypeScript half of `differential.same_answers`: one JSON line in, one line out.
// node --experimental-transform-types ts_decide.mjs sdk/typescript/src/pay
import { registerHooks } from "node:module";
import { resolve } from "node:path";
import { createInterface } from "node:readline";
import { pathToFileURL } from "node:url";

// run the sources as they are, with no build to go stale: they import "./x.js" and are "./x.ts"
registerHooks({
  resolve: (name, context, next) =>
    next(name.startsWith("./") ? name.replace(/\.js$/, ".ts") : name, context),
});
const from = (name) => import(pathToFileURL(resolve(process.argv[2], name)).href);
const { canonicalText, digest, parse } = await from("canon.ts");
const { decide } = await from("decide.ts");

async function answer(line) {
  const { json, intent, terms, ...options } = parse(line);
  if (json !== undefined) return [canonicalText(parse(json)), await digest(parse(json))];
  const d = await decide(intent, terms, options);
  return [canonicalText(d), await digest(d)];
}

for await (const line of createInterface({ input: process.stdin })) {
  const said = await answer(line).catch((e) => ({ refused: `${e.code ?? e.name}: ${e.message}` }));
  process.stdout.write(`${JSON.stringify(said)}\n`);
}
