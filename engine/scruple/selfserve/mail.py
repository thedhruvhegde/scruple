"""Email delivery for self-serve signup: one `Mailer` protocol, four implementations.

    SCRUPLE_MAIL_BACKEND   log (default) | smtp | postmark | resend
    SCRUPLE_MAIL_FROM      the From address (required for smtp, postmark, resend)

    smtp:      SCRUPLE_SMTP_HOST, SCRUPLE_SMTP_PORT (587), SCRUPLE_SMTP_USERNAME,
               SCRUPLE_SMTP_PASSWORD, SCRUPLE_SMTP_TLS = starttls (default) | ssl | off
               (off only for a relay on localhost)
    postmark:  SCRUPLE_POSTMARK_TOKEN (server token), SCRUPLE_POSTMARK_STREAM (outbound)
    resend:    SCRUPLE_RESEND_API_KEY

`LogMailer` writes each email, link included, to the `scruple.selfserve.mail` log: for
development only, since whoever reads the log can use the links. Postmark and Resend are
called over HTTPS with httpx (no SDK); SMTP uses the standard library. A failed send
raises `MailError` with a short reason that never holds a credential.

Every header value is checked for line breaks before it is used, so a crafted address
or organisation name cannot add headers or recipients.
"""

from __future__ import annotations

import logging
import os
import smtplib
import ssl
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Protocol, runtime_checkable

import httpx

LOG = logging.getLogger("scruple.selfserve.mail")
POSTMARK_URL = "https://api.postmarkapp.com/email"
RESEND_URL = "https://api.resend.com/emails"
TIMEOUT = 10.0


class MailError(RuntimeError):
    """The email could not be handed to the provider."""


def _clean(value: str, what: str) -> str:
    if any(c in value for c in "\r\n\x00"):
        raise MailError(f"{what} contains a line break")
    return value


@dataclass(frozen=True)
class Email:
    to: str
    subject: str
    text: str
    html: str | None = None

    def __post_init__(self) -> None:
        _clean(self.to, "recipient")
        _clean(self.subject, "subject")


@runtime_checkable
class Mailer(Protocol):
    """Sends one email or raises `MailError`."""

    def send(self, message: Email) -> None: ...


class LogMailer:
    """Development: log the email (links included) instead of sending it."""

    def send(self, message: Email) -> None:
        LOG.warning(
            "mail (log backend, not sent) to=%s subject=%s\n%s",
            message.to,
            message.subject,
            message.text,
        )


@dataclass
class MemoryMailer:
    """Tests: keep every email in `sent`. `fail` makes every send raise."""

    sent: list[Email] = field(default_factory=list)
    fail: bool = False

    def send(self, message: Email) -> None:
        if self.fail:
            raise MailError("the test mailer refused")
        self.sent.append(message)


SmtpFactory = Callable[[str, int, bool], smtplib.SMTP]
"""(host, port, implicit TLS) -> a connected `smtplib.SMTP` (tests inject a fake)."""


def _smtp(host: str, port: int, implicit_tls: bool) -> smtplib.SMTP:
    if implicit_tls:
        return smtplib.SMTP_SSL(host, port, timeout=TIMEOUT, context=ssl.create_default_context())
    return smtplib.SMTP(host, port, timeout=TIMEOUT)


class SmtpMailer:
    def __init__(
        self,
        host: str,
        sender: str,
        *,
        port: int = 587,
        username: str | None = None,
        password: str | None = None,
        tls: str = "starttls",
        factory: SmtpFactory = _smtp,
    ) -> None:
        if tls not in ("starttls", "ssl", "off"):
            raise ValueError("SCRUPLE_SMTP_TLS must be starttls, ssl or off")
        if tls == "off" and host not in ("localhost", "127.0.0.1", "::1"):
            raise ValueError("SCRUPLE_SMTP_TLS=off is allowed only for a relay on localhost")
        self._host, self._port, self._tls = host, port, tls
        self._user, self._password = username, password
        self._sender = _clean(sender, "sender")
        self._factory = factory

    def send(self, message: Email) -> None:
        msg = EmailMessage()
        msg["From"] = self._sender
        msg["To"] = message.to
        msg["Subject"] = message.subject
        msg.set_content(message.text)
        if message.html is not None:
            msg.add_alternative(message.html, subtype="html")
        try:
            with self._factory(self._host, self._port, self._tls == "ssl") as conn:
                if self._tls == "starttls":
                    conn.starttls(context=ssl.create_default_context())
                if self._user:
                    conn.login(self._user, self._password or "")
                conn.send_message(msg)
        except (OSError, smtplib.SMTPException) as e:
            LOG.warning("smtp send failed: %s", type(e).__name__)
            raise MailError(f"SMTP delivery failed ({type(e).__name__})") from None


class _HttpMailer:
    url: str
    name: str

    def __init__(self, sender: str, *, transport: httpx.BaseTransport | None = None) -> None:
        self._sender = _clean(sender, "sender")
        self._transport = transport

    def _headers(self) -> dict[str, str]:  # pragma: no cover - overridden
        raise NotImplementedError

    def _body(self, message: Email) -> dict[str, object]:  # pragma: no cover - overridden
        raise NotImplementedError

    def send(self, message: Email) -> None:
        try:
            with httpx.Client(transport=self._transport, timeout=TIMEOUT) as c:
                r = c.post(self.url, json=self._body(message), headers=self._headers())
        except httpx.HTTPError as e:
            LOG.warning("%s send failed: %s", self.name, type(e).__name__)
            raise MailError(f"{self.name} unreachable ({type(e).__name__})") from None
        if r.status_code >= 300:
            LOG.warning("%s answered %s", self.name, r.status_code)
            raise MailError(f"{self.name} refused the email (HTTP {r.status_code})")


class PostmarkMailer(_HttpMailer):
    url, name = POSTMARK_URL, "Postmark"

    def __init__(
        self,
        token: str,
        sender: str,
        *,
        stream: str = "outbound",
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        super().__init__(sender, transport=transport)
        self._token, self._stream = token, stream

    def _headers(self) -> dict[str, str]:
        return {"X-Postmark-Server-Token": self._token, "Accept": "application/json"}

    def _body(self, message: Email) -> dict[str, object]:
        body: dict[str, object] = {
            "From": self._sender,
            "To": message.to,
            "Subject": message.subject,
            "TextBody": message.text,
            "MessageStream": self._stream,
        }
        if message.html is not None:
            body["HtmlBody"] = message.html
        return body


class ResendMailer(_HttpMailer):
    url, name = RESEND_URL, "Resend"

    def __init__(
        self, api_key: str, sender: str, *, transport: httpx.BaseTransport | None = None
    ) -> None:
        super().__init__(sender, transport=transport)
        self._key = api_key

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self._key}"}

    def _body(self, message: Email) -> dict[str, object]:
        body: dict[str, object] = {
            "from": self._sender,
            "to": [message.to],
            "subject": message.subject,
            "text": message.text,
        }
        if message.html is not None:
            body["html"] = message.html
        return body


def mailer_from_env(
    env: Mapping[str, str] | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    smtp_factory: SmtpFactory = _smtp,
) -> Mailer:
    """The mailer `SCRUPLE_MAIL_BACKEND` names. A backend without its settings raises
    `ValueError` naming the missing variable (never its value)."""
    e = os.environ if env is None else env
    backend = e.get("SCRUPLE_MAIL_BACKEND", "log").strip().lower() or "log"
    if backend == "log":
        return LogMailer()
    if backend not in ("smtp", "postmark", "resend"):
        raise ValueError("SCRUPLE_MAIL_BACKEND must be log, smtp, postmark or resend")

    def need(name: str) -> str:
        v = e.get(name, "").strip()
        if not v:
            raise ValueError(f"SCRUPLE_MAIL_BACKEND={backend} needs {name}")
        return v

    sender = need("SCRUPLE_MAIL_FROM")
    if backend == "smtp":
        try:
            port = int(e.get("SCRUPLE_SMTP_PORT", "587"))
        except ValueError:
            raise ValueError("SCRUPLE_SMTP_PORT must be a number") from None
        return SmtpMailer(
            need("SCRUPLE_SMTP_HOST"),
            sender,
            port=port,
            username=e.get("SCRUPLE_SMTP_USERNAME") or None,
            password=e.get("SCRUPLE_SMTP_PASSWORD") or None,
            tls=e.get("SCRUPLE_SMTP_TLS", "starttls").strip().lower() or "starttls",
            factory=smtp_factory,
        )
    if backend == "postmark":
        return PostmarkMailer(
            need("SCRUPLE_POSTMARK_TOKEN"),
            sender,
            stream=e.get("SCRUPLE_POSTMARK_STREAM", "outbound").strip() or "outbound",
            transport=transport,
        )
    return ResendMailer(need("SCRUPLE_RESEND_API_KEY"), sender, transport=transport)


__all__ = [
    "Email",
    "LogMailer",
    "MailError",
    "Mailer",
    "MemoryMailer",
    "PostmarkMailer",
    "ResendMailer",
    "SmtpMailer",
    "mailer_from_env",
]
