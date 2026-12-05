"""Outbound HTTP: SSRF, redirects, timeouts, TLS verification.

Finding covered: F-03 (`lens monitor --webhook` accepted `http://localhost.evil.example`,
`http://localhost@evil.example` and metadata addresses; the sandbox's external webhooks
reached private and link-local addresses).
"""

from __future__ import annotations

import ast
import io
from collections.abc import Callable
from contextlib import redirect_stderr
from pathlib import Path
from typing import Any

import httpx
import pytest

from scruple.lens.monitor import webhook_poster
from scruple.sandbox.app import http_deliver
from scruple.sandbox.state import Sandbox

SRC = Path(__file__).resolve().parents[2] / "scruple"
PUBLIC = "93.184.215.14"
ALERT = {"type": "alert", "message": "m", "signal": "grounding"}


class Recorder:
    def __init__(self, status: int = 200, headers: dict[str, str] | None = None) -> None:
        self.seen: list[httpx.Request] = []
        self.status, self.headers = status, headers or {}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.seen.append(req)
        return httpx.Response(self.status, headers=self.headers)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost.evil.example/hook",  # prefix check used to accept these two
        "http://localhost@evil.example/hook",
        "http://127.0.0.1.evil.example/hook",
        "https://user:pw@hooks.example/x",
        "https://169.254.169.254/latest/meta-data",  # cloud metadata
        "https://10.0.0.5/hook",
        "https://192.168.1.10/hook",
        "https://[fd00::1]/hook",
        "https://100.64.0.1/hook",
        "ftp://hooks.example/x",
        "file:///etc/passwd",
        "http://hooks.example/x",  # plain http off loopback
    ],
)
def test_monitor_webhook_refuses_unsafe_urls(url: str) -> None:
    with pytest.raises(ValueError):
        webhook_poster(url, transport=Recorder().transport)


def test_monitor_webhook_checks_the_resolved_address_before_sending() -> None:
    """A public-looking name that resolves to metadata is refused at send time."""
    rec = Recorder()
    post = webhook_poster(
        "https://hooks.example/x",
        transport=rec.transport,
        resolver=lambda h, p: ["169.254.169.254"],
    )
    err = io.StringIO()
    with redirect_stderr(err):
        post(ALERT)
    assert rec.seen == [] and "blocked address" in err.getvalue()


def test_monitor_webhook_pins_the_checked_address_and_ignores_redirects() -> None:
    rec = Recorder(302, {"location": "http://169.254.169.254/"})
    post = webhook_poster("https://hooks.example/x", transport=rec.transport,
                          resolver=lambda h, p: [PUBLIC])  # fmt: skip
    err = io.StringIO()
    with redirect_stderr(err):
        post(ALERT)
    assert len(rec.seen) == 1  # the redirect was not followed
    req = rec.seen[0]
    assert req.url.host == PUBLIC and req.headers["host"] == "hooks.example"
    assert "HTTP 302" in err.getvalue()


def test_monitor_webhook_private_target_needs_the_explicit_flag() -> None:
    rec = Recorder()
    post = webhook_poster("https://hooks.internal/x", transport=rec.transport,
                          resolver=lambda h, p: ["10.1.2.3"], allow_private=True)  # fmt: skip
    post(ALERT)
    assert len(rec.seen) == 1
    loop = Recorder()
    webhook_poster("http://127.0.0.1:9/x", transport=loop.transport)(ALERT)
    webhook_poster("http://[::1]:9/x", transport=loop.transport)(ALERT)
    assert len(loop.seen) == 2


def test_sandbox_external_webhooks_never_reach_private_or_metadata_addresses() -> None:
    sb = Sandbox(0)
    rec = Recorder()

    def resolves_to(addr: str) -> Callable[[str, int], list[str]]:
        return lambda _h, _p: [addr]

    for addr in ("169.254.169.254", "10.0.0.1", "127.0.0.1", "::ffff:10.0.0.1"):
        deliver = http_deliver(
            [sb], allow_external=True, transport=rec.transport, resolver=resolves_to(addr)
        )
        with pytest.raises(ValueError, match="blocked"):
            deliver("https://hooks.example/x", {"id": "evt_1"})
    with pytest.raises(ValueError, match="blocked"):
        http_deliver([sb], allow_external=True, transport=rec.transport)(
            "http://169.254.169.254/latest", {"id": "evt_1"}
        )
    assert rec.seen == []
    ok = http_deliver([sb], allow_external=True, transport=rec.transport,
                      resolver=lambda h, p: [PUBLIC])  # fmt: skip
    assert ok("https://hooks.example/x", {"id": "evt_1"}) == 200
    sent = rec.seen[-1]
    assert sent.url.host == PUBLIC and sent.headers["Scrumple-Signature"].startswith("t=")


def test_sandbox_loopback_webhooks_do_not_follow_redirects() -> None:
    sb = Sandbox(0)
    rec = Recorder(307, {"location": "http://169.254.169.254/"})
    deliver = http_deliver([sb], transport=rec.transport)
    assert deliver("http://127.0.0.1:9/hook", {"id": "evt_1"}) == 307
    assert len(rec.seen) == 1
    with pytest.raises(ValueError, match="loopback"):
        deliver("http://localhost.evil.example/hook", {"id": "evt_1"})


# --- static checks over every HTTP client in the source -------------------------------------


def _calls() -> list[tuple[str, ast.Call]]:
    out: list[tuple[str, ast.Call]] = []
    for p in sorted(SRC.rglob("*.py")):
        for node in ast.walk(ast.parse(p.read_text())):
            if isinstance(node, ast.Call):
                out.append((p.relative_to(SRC).as_posix(), node))
    return out


def _name(node: ast.Call) -> str:
    return ast.unparse(node.func)


def test_tls_verification_is_never_disabled() -> None:
    bad = []
    for rel, node in _calls():
        for k in node.keywords:
            if k.arg == "verify" and isinstance(k.value, ast.Constant) and k.value.value is False:
                bad.append(f"{rel}:{node.lineno}")
            if k.arg == "follow_redirects" and isinstance(k.value, ast.Constant) and k.value.value:
                bad.append(f"{rel}:{node.lineno} follow_redirects=True")
        if _name(node) == "ssl._create_unverified_context":
            bad.append(f"{rel}:{node.lineno} unverified TLS context")
    for p in sorted(SRC.rglob("*.py")):
        text = p.read_text()
        assert "check_hostname = False" not in text and "CERT_NONE" not in text, p
    assert bad == []


def test_every_outbound_http_call_sets_a_timeout() -> None:
    """httpx's default is 5 s, but every client states its own; urllib has none."""
    names = {"httpx.Client", "httpx.AsyncClient", "httpx.post", "httpx.get", "httpx.request",
             "urllib.request.urlopen"}  # fmt: skip
    bad = []
    for rel, node in _calls():
        # a call that forwards **kwargs is checked where those are built
        kws = {k.arg for k in node.keywords}
        if _name(node) in names and "timeout" not in kws and None not in kws:
            bad.append(f"{rel}:{node.lineno} {_name(node)}")
    assert bad == [], bad


def test_safehttp_ignores_proxy_environment_and_redirects(monkeypatch: Any) -> None:
    from scruple.integrations.safehttp import SafeHttp

    monkeypatch.setenv("HTTPS_PROXY", "http://169.254.169.254:3128")
    rec = Recorder(301, {"location": "https://10.0.0.1/"})
    s = SafeHttp(transport=rec.transport, resolver=lambda h, p: [PUBLIC])
    assert s.get("https://hooks.example/x").status_code == 301
    assert len(rec.seen) == 1
