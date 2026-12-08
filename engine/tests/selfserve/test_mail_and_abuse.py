"""Mail backends (Postmark and Resend over a mock transport, SMTP with a fake server),
their configuration from the environment, address checks, the disposable list and the
signup settings. No network."""

from __future__ import annotations

import json
import logging
from email.message import EmailMessage
from typing import Any, ClassVar

import httpx
import pytest

from scruple.selfserve.abuse import (
    DISPOSABLE_DOMAINS,
    AddressError,
    RateLimited,
    Throttle,
    is_blocked,
    normalize_email,
)
from scruple.selfserve.config import (
    SelfServeConfig,
    SelfServeConfigError,
    console_session_secret,
)
from scruple.selfserve.mail import (
    POSTMARK_URL,
    RESEND_URL,
    Email,
    LogMailer,
    MailError,
    PostmarkMailer,
    ResendMailer,
    SmtpMailer,
    mailer_from_env,
)
from scruple.selfserve.service import slug, subject_for

MSG = Email(to="ana@acme.dev", subject="Confirm", text="link: https://app.test/x", html="<p>x</p>")


class Recorder:
    def __init__(self, status: int = 200) -> None:
        self.requests: list[httpx.Request] = []
        self.status = status

    def transport(self) -> httpx.MockTransport:
        def handler(req: httpx.Request) -> httpx.Response:
            self.requests.append(req)
            return httpx.Response(self.status, json={"ok": self.status < 300})

        return httpx.MockTransport(handler)


def test_postmark_request_shape() -> None:
    rec = Recorder()
    PostmarkMailer("pm-token", "Scrumple <no-reply@scrumple.test>", transport=rec.transport()).send(
        MSG
    )
    (req,) = rec.requests
    assert str(req.url) == POSTMARK_URL and req.headers["X-Postmark-Server-Token"] == "pm-token"
    body = json.loads(req.content)
    assert body == {
        "From": "Scrumple <no-reply@scrumple.test>",
        "To": "ana@acme.dev",
        "Subject": "Confirm",
        "TextBody": MSG.text,
        "HtmlBody": "<p>x</p>",
        "MessageStream": "outbound",
    }


def test_resend_request_shape_and_errors_hide_the_key() -> None:
    rec = Recorder()
    ResendMailer("re_secret_key", "no-reply@scrumple.test", transport=rec.transport()).send(MSG)
    (req,) = rec.requests
    assert str(req.url) == RESEND_URL and req.headers["Authorization"] == "Bearer re_secret_key"
    assert json.loads(req.content)["to"] == ["ana@acme.dev"]
    bad = Recorder(422)
    with pytest.raises(MailError, match="HTTP 422") as e:
        ResendMailer("re_secret_key", "x@scrumple.test", transport=bad.transport()).send(MSG)
    assert "re_secret_key" not in str(e.value)

    def boom(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    with pytest.raises(MailError, match="unreachable"):
        PostmarkMailer("t", "x@scrumple.test", transport=httpx.MockTransport(boom)).send(MSG)


class FakeSMTP:
    instances: ClassVar[list[FakeSMTP]] = []

    def __init__(self, host: str, port: int, implicit: bool) -> None:
        self.host, self.port, self.implicit = host, port, implicit
        self.calls: list[str] = []
        self.sent: list[EmailMessage] = []
        FakeSMTP.instances.append(self)

    def __enter__(self) -> FakeSMTP:
        return self

    def __exit__(self, *a: object) -> None:
        self.calls.append("quit")

    def starttls(self, context: Any = None) -> None:
        self.calls.append("starttls")

    def login(self, user: str, password: str) -> None:
        self.calls.append(f"login:{user}")

    def send_message(self, msg: EmailMessage) -> None:
        self.sent.append(msg)


def test_smtp_starttls_login_and_message() -> None:
    FakeSMTP.instances.clear()
    m = SmtpMailer(
        "smtp.example.com",
        "no-reply@scrumple.test",
        username="u",
        password="p",
        factory=FakeSMTP,  # type: ignore[arg-type]
    )
    m.send(MSG)
    (s,) = FakeSMTP.instances
    assert (s.host, s.port, s.implicit) == ("smtp.example.com", 587, False)
    assert s.calls == ["starttls", "login:u", "quit"]
    (msg,) = s.sent
    assert msg["To"] == "ana@acme.dev" and msg["Subject"] == "Confirm"
    with pytest.raises(ValueError, match="localhost"):
        SmtpMailer("smtp.example.com", "x@y.test", tls="off")


def test_header_injection_is_refused() -> None:
    with pytest.raises(MailError):
        Email(to="a@b.dev\r\nBcc: all@b.dev", subject="x", text="y")
    with pytest.raises(MailError):
        Email(to="a@b.dev", subject="x\nBcc: z", text="y")


def test_log_mailer_logs(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, "scruple.selfserve.mail"):
        LogMailer().send(MSG)
    assert "not sent" in caplog.text and "https://app.test/x" in caplog.text


def test_mailer_from_env() -> None:
    assert isinstance(mailer_from_env({}), LogMailer)
    pm = mailer_from_env(
        {
            "SCRUPLE_MAIL_BACKEND": "postmark",
            "SCRUPLE_MAIL_FROM": "a@scrumple.test",
            "SCRUPLE_POSTMARK_TOKEN": "t",
        }
    )
    assert isinstance(pm, PostmarkMailer)
    rs = mailer_from_env(
        {
            "SCRUPLE_MAIL_BACKEND": "resend",
            "SCRUPLE_MAIL_FROM": "a@x.test",
            "SCRUPLE_RESEND_API_KEY": "k",
        }
    )
    assert isinstance(rs, ResendMailer)
    sm = mailer_from_env(
        {"SCRUPLE_MAIL_BACKEND": "smtp", "SCRUPLE_MAIL_FROM": "a@x.test", "SCRUPLE_SMTP_HOST": "h"}
    )
    assert isinstance(sm, SmtpMailer)
    with pytest.raises(ValueError, match="SCRUPLE_RESEND_API_KEY"):
        mailer_from_env({"SCRUPLE_MAIL_BACKEND": "resend", "SCRUPLE_MAIL_FROM": "a@x.test"})
    with pytest.raises(ValueError, match="SCRUPLE_MAIL_FROM"):
        mailer_from_env({"SCRUPLE_MAIL_BACKEND": "smtp"})
    with pytest.raises(ValueError, match="must be"):
        mailer_from_env({"SCRUPLE_MAIL_BACKEND": "carrier-pigeon"})


@pytest.mark.parametrize(
    ("raw", "out"),
    [
        ("  Ana@ACME.dev ", ("ana@acme.dev", "acme.dev")),
        ("a.b+tag@sub.acme.co.uk", ("a.b+tag@sub.acme.co.uk", "sub.acme.co.uk")),
    ],
)
def test_normalize_email(raw: str, out: tuple[str, str]) -> None:
    assert normalize_email(raw) == out


@pytest.mark.parametrize(
    "raw",
    ["", "a", "a@b", "a@@b.dev", "a b@c.dev", "a@b.dev\nx@c.dev", "a@-b.dev", "x" * 250 + "@a.dev"],
)
def test_malformed_addresses(raw: str) -> None:
    with pytest.raises(AddressError):
        normalize_email(raw)


def test_disposable_domains_and_subdomains() -> None:
    assert "mailinator.com" in DISPOSABLE_DOMAINS
    assert is_blocked("mailinator.com") and is_blocked("x.Mailinator.com")
    assert not is_blocked("notmailinator.com") and not is_blocked("acme.dev")
    assert is_blocked("corp.example", frozenset({"corp.example"}))


def test_throttle_charges_per_hour() -> None:
    t = Throttle()
    for _ in range(4):
        t.take("k", 4, "things")
    with pytest.raises(RateLimited) as e:
        t.take("k", 4, "things")
    assert "too many things" in str(e.value) and e.value.retry_after > 0
    t.take("other", 4, "things")  # separate key, separate bucket


def test_config_from_env() -> None:
    off = SelfServeConfig.from_env({})
    assert not off.enabled
    on = SelfServeConfig.from_env(
        {
            "SCRUPLE_SIGNUP": "on",
            "SCRUPLE_SIGNUP_BASE_URL": "https://app.scrumple.test/",
            "SCRUPLE_SIGNUP_BLOCKED_DOMAINS": "@Spam.example, other.example",
            "SCRUPLE_SIGNUP_IP_PER_HOUR": "7",
        }
    )
    assert on.base_url == "https://app.scrumple.test" and on.ip_per_hour == 7
    assert on.blocked_domains == frozenset({"spam.example", "other.example"})
    for bad in (
        {"SCRUPLE_SIGNUP": "on"},
        {"SCRUPLE_SIGNUP": "on", "SCRUPLE_SIGNUP_BASE_URL": "http://app.example.com"},
        {"SCRUPLE_SIGNUP_IP_PER_HOUR": "0"},
        {"SCRUPLE_SIGNUP_IP_PER_HOUR": "many"},
    ):
        with pytest.raises(SelfServeConfigError):
            SelfServeConfig.from_env(bad)
    assert SelfServeConfig.from_env(
        {"SCRUPLE_SIGNUP": "on", "SCRUPLE_SIGNUP_BASE_URL": "http://localhost:8000"}
    ).enabled


def test_console_session_secret_needs_signup_and_a_long_secret() -> None:
    long = "s" * 32
    assert console_session_secret({"SCRUPLE_CONSOLE_SECRET": long}) is None
    assert (
        console_session_secret({"SCRUPLE_SIGNUP": "on", "SCRUPLE_CONSOLE_SECRET": "short"}) is None
    )
    got = console_session_secret({"SCRUPLE_SIGNUP": "on", "SCRUPLE_CONSOLE_SECRET": long})
    assert got == long.encode()


def test_slug_and_subject() -> None:
    assert slug("Acme Payments, Inc.") == "acme-payments-inc"
    assert slug("!!") == "team" and len(slug("x" * 200)) <= 40
    assert subject_for("ana@acme.dev", "acme-1") == "ana@acme.dev"
    assert subject_for("a+b@acme.dev", "acme-1") == "owner@acme-1"
