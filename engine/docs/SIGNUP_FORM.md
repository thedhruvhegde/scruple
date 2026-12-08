# "Get a free API key": the website form (spec and snippet)

A drop-in form for the static site (for example on `/pricing/` under the free plan,
or on the home page). It posts to `POST /v1/signup` on the API host and shows the
answer inline. Nothing here is live yet: the lead adds it to the site. The flow behind
it is docs/SELF_SERVE.md.

## Server settings it needs

```bash
SCRUPLE_SIGNUP=on
SCRUPLE_SIGNUP_BASE_URL=https://api.scrumple.org        # where the emailed links point
SCRUPLE_SIGNUP_ALLOWED_ORIGINS=https://www.scrumple.org  # lets the site's page post (CORS)
SCRUPLE_SIGNUP_TERMS_VERSION=2026-12-03                  # the date on /terms/
SCRUPLE_CONSOLE_SECRET=...                               # 32+ characters
SCRUPLE_MAIL_BACKEND=postmark SCRUPLE_MAIL_FROM="Scrumple <keys@scrumple.org>" SCRUPLE_POSTMARK_TOKEN=...
```

When the terms page changes, change `data-terms` in the form and
`SCRUPLE_SIGNUP_TERMS_VERSION` together; a mismatch is refused with a 400 that names
the current version.

## Contract

`POST {API}/v1/signup`, `Content-Type: application/json`, no cookies:

```json
{"email": "ana@acme.dev", "org_name": "Acme Payments", "accepted_terms_version": "2026-12-03"}
```

| Status | Body | Show |
|---|---|---|
| 202 | `{"status": "pending", "detail": "..."}` | "Check your inbox" (the same for new and known addresses) |
| 400 | `{"detail": "use a work email address ..."}` and similar | `detail` next to the form |
| 422 | `{"detail": [ ... ]}` (schema) | "Check the fields and try again" |
| 429 | `{"detail": "too many ..."}`, `Retry-After` | `detail` |
| 502 / 503 | `{"detail": "..."}` | "Signup is unavailable right now; try again later" |

## Snippet

Plain HTML, one small script, no dependencies. Class names follow the site's
`.btn` grammar; colours come from the site's palette variables (`site.css`), with
fallbacks so the block also works on its own.

```html
<section class="free-key" aria-labelledby="free-key-h">
  <h2 id="free-key-h">Get a free API key</h2>
  <p>Free plan: 200 cases per CI run, 10,000 Guard checks a month. No card.</p>
  <form id="free-key-form" data-api="https://api.scrumple.org" data-terms="2026-12-03" novalidate>
    <label>Work email
      <input type="email" name="email" required maxlength="254" autocomplete="email">
    </label>
    <label>Organisation
      <input type="text" name="org_name" required minlength="2" maxlength="120" autocomplete="organization">
    </label>
    <label class="hp" aria-hidden="true">Leave empty
      <input type="text" name="website" tabindex="-1" autocomplete="off">
    </label>
    <label class="terms">
      <input type="checkbox" name="terms" required>
      I accept the <a href="/terms/">terms</a> (3 December 2026).
    </label>
    <button class="btn" type="submit">Email me a key</button>
    <p class="free-key-msg" role="status" aria-live="polite"></p>
  </form>
</section>

<style>
  .free-key form { display: grid; gap: 12px; max-width: 420px; }
  .free-key label { display: grid; gap: 6px; font-family: var(--f-mono, ui-monospace, monospace); font-size: 12px; color: var(--muted, #BFB7A3); }
  .free-key label.terms { display: flex; gap: 8px; align-items: baseline; font-family: inherit; font-size: 14px; }
  .free-key input[type="email"], .free-key input[type="text"] { font: inherit; font-size: 15px; color: var(--fg, #ECE6D6); background: var(--panel, #121511); border: 1px solid var(--rule-strong, #3A3F35); padding: 10px 12px; }
  .free-key .hp { position: absolute; left: -10000px; width: 1px; height: 1px; overflow: hidden; }
  .free-key-msg { min-height: 1.5em; font-size: 14px; }
  .free-key-msg.ok { color: var(--accent, #5DCB83); }
  .free-key-msg.bad { color: var(--block-text, #EE9272); }
</style>

<script>
(() => {
  const form = document.getElementById("free-key-form");
  if (!form) return;
  const msg = form.querySelector(".free-key-msg");
  const say = (text, ok) => { msg.textContent = text; msg.className = "free-key-msg " + (ok ? "ok" : "bad"); };
  form.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const f = new FormData(form);
    if (f.get("website")) { say("Check your inbox for a link.", true); return; }  // a bot filled the honeypot
    if (!form.checkValidity()) { say("Enter a work email, your organisation and accept the terms.", false); return; }
    const button = form.querySelector("button");
    button.disabled = true;
    try {
      const r = await fetch(form.dataset.api + "/v1/signup", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "omit",
        body: JSON.stringify({
          email: String(f.get("email") || "").trim(),
          org_name: String(f.get("org_name") || "").trim(),
          accepted_terms_version: form.dataset.terms,
        }),
      });
      const body = await r.json().catch(() => ({}));
      if (r.status === 202) { say("Check your inbox: the link confirms your address and shows your key once.", true); form.reset(); }
      else if (r.status === 400 || r.status === 429) { say(typeof body.detail === "string" ? body.detail : "Please try again.", false); }
      else if (r.status === 422) { say("Check the fields and try again.", false); }
      else { say("Signup is unavailable right now; please try again later.", false); }
    } catch (e) {
      say("Could not reach Scrumple; please try again.", false);
    } finally {
      button.disabled = false;
    }
  });
})();
</script>
```

Notes for the page:

- The script only reads the form and writes text with `textContent`; it never inserts
  HTML from the response.
- The honeypot field is never sent; the API refuses unknown fields anyway.
- Without JavaScript the form does nothing (it has no `action`), so add a `<noscript>`
  line pointing to `mailto:` or the console's `/console/signin` if wanted.
- The site's CSP (if one is added later) must allow `connect-src https://api.scrumple.org`.
- Returning users sign in at `https://api.scrumple.org/console/signin`.
