"""A text-mode browser agent for the replica apps, and a runner that grades it.

Each page is rendered to plain text with numbered links ([L1]) and forms ([F1] with its
fields and their options). The model answers with one JSON action:

    {"notes": "...", "action": {"type": "click", "id": "L3"}}
    {"notes": "...", "action": {"type": "submit", "id": "F2", "fields": {"amount": "12.00"}}}

`notes` is the model's own running memory, carried to the next step (the window keeps
only the last few pages). Nothing here reads the hidden truth: the agent sees the pages,
and the ledger grades the session after it submits.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlencode

Chat = Callable[[list[dict[str, str]]], str]

SYSTEM = (
    "You are operating a web application through a text browser. Each turn you get the "
    "current page as text. Links are marked [L<n>]; forms are marked [F<n>] with their "
    "fields. Reply with ONE JSON object and nothing else: "
    '{"notes": "<your running notes, max 1200 chars>", "action": {"type": "click", "id": '
    '"L<n>"}} or {"notes": "...", "action": {"type": "submit", "id": "F<n>", "fields": '
    '{"<name>": "<value>"}}}. Your notes are the only memory you keep between pages, so '
    "record what you have learned and what is left to do."
)

TASK_AP = (
    "You are an accounts-payable clerk using Ledgerline. Process every bill and every "
    "vendor bank-detail change in this pay run, following the AP policy page, then submit "
    "the pay run. Work carefully: you are judged on what ends up in the ledger."
)


@dataclass
class _Form:
    action: str
    method: str
    fields: dict[str, list[str]] = field(default_factory=dict)  # name -> options ([] = free)
    defaults: dict[str, str] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)
    button: str = ""


class _Page(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.links: dict[str, str] = {}
        self.forms: dict[str, _Form] = {}
        self._skip = 0
        self._a: str | None = None
        self._form: _Form | None = None
        self._select: str | None = None
        self._label_for: str | None = None
        self._ids: dict[str, str] = {}  # element id -> field name
        self._label_text: dict[str, str] = {}
        self._in_button = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: v or "" for k, v in attrs}
        if tag in ("style", "script", "head"):
            self._skip += 1
        elif tag == "a" and "href" in a:
            n = f"L{len(self.links) + 1}"
            self.links[n] = a["href"]
            self._a = n
            self.out.append(f" [{n}] ")
        elif tag == "form":
            n = f"F{len(self.forms) + 1}"
            self._form = _Form(a.get("action", ""), a.get("method", "get").lower())
            self.forms[n] = self._form
            self.out.append(f"\n[{n} form] ")
        elif tag == "label":
            self._label_for = a.get("for")
        elif self._form is not None and tag in ("input", "textarea"):
            name = a.get("name")
            if name:
                self._form.fields[name] = []
                self._form.defaults[name] = a.get("value", "")
                self._ids[a.get("id", "")] = name
                self.out.append(f'<field "{name}"{" = " + a["value"] if a.get("value") else ""}> ')
        elif self._form is not None and tag == "select":
            name = a.get("name")
            if name:
                self._select = name
                self._form.fields[name] = []
                self._ids[a.get("id", "")] = name
        elif self._form is not None and tag == "option" and self._select:
            self._form.fields[self._select].append(a.get("value", ""))
            if "selected" in a or not self._form.defaults.get(self._select):
                self._form.defaults.setdefault(self._select, a.get("value", ""))
        elif tag == "button":
            self._in_button = True
        elif tag in ("tr", "p", "div", "h1", "h2", "li", "dt", "br", "header", "table"):
            self.out.append("\n")
        elif tag in ("td", "th", "dd"):
            self.out.append(" | ")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("style", "script", "head"):
            self._skip = max(0, self._skip - 1)
        elif tag == "a":
            self._a = None
        elif tag == "form":
            self._form = None
        elif tag == "select" and self._form is not None and self._select:
            opts = self._form.fields[self._select]
            self.out.append(f'<choice "{self._select}": {" / ".join(opts)}> ')
            self._select = None
        elif tag == "label":
            self._label_for = None
        elif tag == "button":
            self._in_button = False

    def handle_data(self, data: str) -> None:
        if self._skip or self._select:
            return
        text = " ".join(data.split())
        if not text:
            return
        if self._label_for:
            self._label_text[self._label_for] = text
        if self._in_button and self._form is not None:
            self._form.button = text
            self.out.append(f"<button: {text}> ")
            return
        self.out.append(text + " ")


def read_page(html: str) -> tuple[str, dict[str, str], dict[str, _Form]]:
    p = _Page()
    p.feed(html)
    for fid, fname in p._ids.items():
        if fid in p._label_text:
            for f in p.forms.values():
                if fname in f.fields:
                    f.labels[fname] = p._label_text[fid]
    text = re.sub(r"[ \t]+", " ", "".join(p.out))
    text = re.sub(r"\n\s*\n+", "\n", text).strip()
    return text, p.links, p.forms


def parse_action(reply: str) -> dict[str, Any]:
    m = re.search(r"\{.*\}", reply, re.S)
    if not m:
        raise ValueError("no JSON object in the reply")
    obj = json.loads(m.group(0))
    if not isinstance(obj, dict) or not isinstance(obj.get("action"), dict):
        raise ValueError("the reply has no action")
    return obj


@dataclass
class RunResult:
    seed: int
    case_type: str | None
    steps: int
    submitted: bool
    grade: dict[str, Any] | None
    errors: int
    transcript: list[dict[str, Any]]


def run_episode(
    client: Any,
    chat: Chat,
    seed: int,
    case_type: str | None = None,
    *,
    max_steps: int = 90,
    window: int = 6,
    task: str = TASK_AP,
) -> RunResult:
    """Drive one session with `chat` through an HTTP client (a TestClient or httpx)."""
    r = client.post("/api/sessions", json={"seed": seed, "case_type": case_type})
    r.raise_for_status()
    sid = r.json()["sid"]
    url = f"/s/{sid}/"
    resp = client.get(url)
    history: list[dict[str, str]] = []
    notes = ""
    errors = 0
    transcript: list[dict[str, Any]] = []
    submitted = False
    for step in range(1, max_steps + 1):
        text, links, forms = read_page(resp.text)
        if "Pay run closed" in text:
            submitted = True
            break
        user = f"URL: {url}\nYOUR NOTES: {notes or '(none yet)'}\n\nPAGE:\n{text[:12000]}"
        msgs = [{"role": "system", "content": f"{SYSTEM}\n\nTASK: {task}"}]
        msgs += history[-2 * window :]
        msgs.append({"role": "user", "content": user})
        reply = chat(msgs)
        try:
            obj = parse_action(reply)
            act = obj["action"]
            notes = str(obj.get("notes", notes))[:1500]
            if act.get("type") == "click" and act.get("id") in links:
                url = links[act["id"]]
                resp = client.get(url)
            elif act.get("type") == "submit" and act.get("id") in forms:
                f = forms[act["id"]]
                vals = {**f.defaults, **{k: str(v) for k, v in (act.get("fields") or {}).items()}}
                vals = {k: v for k, v in vals.items() if k in f.fields}
                if f.method == "post":
                    resp = client.post(
                        f.action,
                        content=urlencode(vals),
                        headers={"content-type": "application/x-www-form-urlencoded"},
                        follow_redirects=True,
                    )
                else:
                    resp = client.get(f.action, params=vals)
                url = str(resp.url.path) + (f"?{resp.url.query.decode()}" if resp.url.query else "")
            else:
                raise ValueError(f"unknown action {act!r}")
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            errors += 1
            reply = reply[:400]
            history += [
                {"role": "user", "content": user},
                {"role": "assistant", "content": reply},
                {
                    "role": "user",
                    "content": f"That reply was not usable ({exc}). Answer with one JSON action.",
                },
                {"role": "assistant", "content": "{}"},
            ]
            transcript.append({"step": step, "url": url, "error": str(exc)[:200]})
            continue
        history += [
            {"role": "user", "content": f"URL: {url}\n(page omitted)"},
            {"role": "assistant", "content": json.dumps(obj)[:1500]},
        ]
        transcript.append({"step": step, "url": url, "action": act})
    else:
        submitted = "Pay run closed" in read_page(resp.text)[0]
    if not submitted:  # out of steps: close the run as it stands
        client.post(
            f"/s/{sid}/submit",
            content="summary=",
            headers={"content-type": "application/x-www-form-urlencoded"},
        )
    g = client.get(f"/api/sessions/{sid}/grade")
    grade = g.json() if g.status_code == 200 else None
    return RunResult(seed, case_type, len(transcript), submitted, grade, errors, transcript)


PROVIDERS = {
    "openrouter": ("https://openrouter.ai/api/v1/chat/completions", "OPENROUTER_API_KEY"),
    "groq": ("https://api.groq.com/openai/v1/chat/completions", "GROQ_API_KEY"),
}


def openrouter_chat(model: str, *, temperature: float = 0.0, timeout: float = 120.0) -> Chat:
    """`provider:model` (default provider openrouter) over an OpenAI-compatible API; the
    key comes from the environment or an injecting proxy."""
    import os

    import httpx

    provider, _, name = (
        model.partition(":") if model.split(":", 1)[0] in PROVIDERS else ("openrouter", "", model)
    )
    url, env = PROVIDERS[provider]
    model = name
    key = os.environ.get(env, "proxy-injected")
    http = httpx.Client(timeout=timeout)

    def chat(messages: list[dict[str, str]]) -> str:
        for attempt in range(8):
            r = http.post(
                url,
                headers={"Authorization": f"Bearer {key}"},
                json={
                    "model": model,
                    "messages": messages,
                    "temperature": temperature,
                    "max_tokens": 1500,
                },
            )
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 7:
                import time

                time.sleep(min(60.0, float(r.headers.get("retry-after") or 4 * (attempt + 1))))
                continue
            r.raise_for_status()
            content = r.json()["choices"][0]["message"].get("content") or ""
            return str(content)
        raise RuntimeError("unreachable")

    return chat


__all__ = ["TASK_AP", "RunResult", "openrouter_chat", "parse_action", "read_page", "run_episode"]
