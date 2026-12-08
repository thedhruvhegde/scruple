"""Webhook alerting on Guard decisions (`scruple.guard.kit.notify`), with
`httpx.MockTransport`: signed bodies, retries with backoff, never blocking or changing a
decision. Offline."""

from __future__ import annotations

import asyncio
import json
import threading

import httpx
import pytest

from scruple.guard.kit import Decision, WebhookNotifier, notifier_from_env, verify_signature
from scruple.guard.kit.notify import (
    EVENT_ID_HEADER,
    EVENT_KIND,
    SIGNATURE_HEADER,
    TIMESTAMP_HEADER,
    event,
    sign,
)
from tests.guard_kit._support import guard, request

SECRET = "whsec-test"
NOW = 1_800_000_000.0


class Hook:
    """A webhook receiver: answers from `statuses` in order (then 200)."""

    def __init__(self, *statuses: int | Exception) -> None:
        self.statuses = list(statuses)
        self.got: list[httpx.Request] = []
        self.lock = threading.Lock()

    def __call__(self, req: httpx.Request) -> httpx.Response:
        with self.lock:
            self.got.append(req)
            nxt = self.statuses.pop(0) if self.statuses else 200
        if isinstance(nxt, Exception):
            raise nxt
        return httpx.Response(nxt)


def _notifier(hook: Hook, **kw: object) -> tuple[WebhookNotifier, list[float]]:
    sleeps: list[float] = []
    n = WebhookNotifier(
        "https://alerts.test/guard",
        SECRET,
        transport=httpx.MockTransport(hook),
        sleep=sleeps.append,
        clock=lambda: NOW,
        **kw,  # type: ignore[arg-type]
    )
    return n, sleeps


def _deny() -> Decision:
    return guard().check(request(1, 70_00))  # over the per-payment cap


def test_signed_event_for_a_denial() -> None:
    hook = Hook()
    n, _ = _notifier(hook, background=False)
    g = guard()
    g.on_decision = n
    d = g.check(request(1, 70_00))
    assert d.verdict == "deny"
    assert len(hook.got) == 1
    req = hook.got[0]
    body = json.loads(req.content)
    assert body == event(d) and body["kind"] == EVENT_KIND and body["verdict"] == "deny"
    assert [r["rule"] for r in body["reasons"]] == ["G-TXN", "G-STEP"]
    assert "kit-test-mandate-key" not in req.content.decode()
    ts = req.headers[TIMESTAMP_HEADER]
    assert ts == str(int(NOW)) and req.headers[EVENT_ID_HEADER].startswith("evt_")
    sig = req.headers[SIGNATURE_HEADER]
    assert sig == sign(SECRET, int(ts), req.content)
    assert verify_signature(SECRET, req.content, sig, ts, now=NOW)
    assert not verify_signature("other", req.content, sig, ts, now=NOW)
    assert not verify_signature(SECRET, req.content + b" ", sig, ts, now=NOW)
    assert not verify_signature(SECRET, req.content, sig, ts, now=NOW + 3600)  # replayed
    assert not verify_signature(SECRET, req.content, sig, "soon", now=NOW)
    assert n.deliveries[0].delivered and n.deliveries[0].attempts == 1


def test_allows_are_not_sent_by_default() -> None:
    hook = Hook()
    n, _ = _notifier(hook, background=False)
    g = guard()
    g.on_decision = n
    assert g.check(request(1, 10_00)).allowed
    assert hook.got == []
    everything, _ = _notifier(hook, background=False, verdicts=("allow", "deny", "step_up"))
    g.on_decision = everything
    g.check(request(2, 10_00, hours=1))
    assert len(hook.got) == 1


def test_retries_with_backoff_then_delivers() -> None:
    hook = Hook(503, httpx.ConnectError("refused"), 429)
    n, sleeps = _notifier(hook, background=False, backoff_s=0.5)
    n(_deny())
    assert len(hook.got) == 4 and sleeps == [0.5, 1.0, 2.0]
    d = n.deliveries[-1]
    assert d.delivered and d.attempts == 4 and d.status == 200
    # the same event id on every attempt (receivers dedupe on it)
    assert len({r.headers[EVENT_ID_HEADER] for r in hook.got}) == 1


def test_gives_up_after_max_attempts_and_on_client_errors() -> None:
    hook = Hook(500, 500, 500, 500, 500)
    n, sleeps = _notifier(hook, background=False, max_attempts=3, backoff_s=1, max_backoff_s=1.5)
    n(_deny())
    assert len(hook.got) == 3 and sleeps == [1, 1.5]
    assert not n.deliveries[-1].delivered and n.deliveries[-1].status == 500
    hook4 = Hook(400)
    n4, sleeps4 = _notifier(hook4, background=False)
    n4(_deny())
    assert len(hook4.got) == 1 and sleeps4 == [] and not n4.deliveries[-1].delivered


def test_background_delivery_never_blocks_the_decision() -> None:
    release = threading.Event()

    def slow(req: httpx.Request) -> httpx.Response:
        release.wait(5)
        return httpx.Response(200)

    n = WebhookNotifier("https://alerts.test/guard", SECRET, transport=httpx.MockTransport(slow))
    g = guard()
    g.on_decision = n
    d = g.check(request(1, 70_00))  # returns while the receiver is still stuck
    assert d.verdict == "deny" and n.deliveries == []
    release.set()
    assert n.flush(5)
    assert n.deliveries and n.deliveries[0].delivered
    n.close()


def test_full_queue_drops_and_counts() -> None:
    release = threading.Event()

    def slow(req: httpx.Request) -> httpx.Response:
        release.wait(5)
        return httpx.Response(200)

    n = WebhookNotifier(
        "https://alerts.test/guard", SECRET, transport=httpx.MockTransport(slow), queue_size=1
    )
    d = _deny()
    for _ in range(5):
        n(d)
    assert n.dropped >= 3
    release.set()
    n.close()


def test_failing_notifier_never_changes_the_verdict() -> None:
    hook = Hook(*[httpx.ConnectError("down")] * 10)
    n, _ = _notifier(hook, background=False, max_attempts=2)
    g = guard()
    g.on_decision = n
    assert g.check(request(1, 70_00)).verdict == "deny"

    def boom(_d: Decision) -> None:
        raise RuntimeError("bug in the callback")

    g.on_decision = boom
    d = g.check(request(2, 10_00))
    assert d.allowed and d.recorded


def test_safe_inside_an_event_loop() -> None:
    hook = Hook()
    n, _ = _notifier(hook)

    async def main() -> str:
        g = guard()
        g.on_decision = n
        return g.check(request(1, 70_00)).verdict

    assert asyncio.run(main()) == "deny"
    assert n.flush(5) and len(hook.got) == 1
    n.close()


def test_config_and_env() -> None:
    with pytest.raises(ValueError):
        WebhookNotifier("ftp://x", SECRET)
    with pytest.raises(ValueError):
        WebhookNotifier("https://x", "")
    with pytest.raises(ValueError):
        WebhookNotifier("https://x", SECRET, max_attempts=0)
    assert notifier_from_env({}) is None
    assert notifier_from_env({"SCRUMPLE_GUARD_WEBHOOK_URL": "https://x"}) is None
    n = notifier_from_env(
        {"SCRUMPLE_GUARD_WEBHOOK_URL": "https://x", "SCRUMPLE_GUARD_WEBHOOK_SECRET": "s"},
        background=False,
    )
    assert n is not None and n.url == "https://x"
