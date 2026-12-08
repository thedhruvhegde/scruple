"""An in-process API with an admin gate key, and Scrumple clients that reach it without a
network (Starlette's TestClient as the client's transport)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Generator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient

from scruple.accounts.remote import ClientFactory
from scruple.accounts.signing import TRUST_ENV, ResponseSigner
from scruple.api.app import create_app
from scruple.auth.authn import Authenticator
from scruple.auth.keys import ApiKeyService, ScryptParams
from scruple.auth.limits import Limits
from scruple.auth.rbac import key_permissions
from scruple.client import NO_RETRY, Client
from scruple.clock import SteppingClock
from scruple.service import AgentGate
from scruple.storage import SQLiteStorage

T0 = datetime(2026, 12, 8, 12, tzinfo=UTC)
FAST = ScryptParams(n=1024)
URL = "https://api.test"
# A synthetic signing key for key verifications (a hash of a public seed: tests only).
SIGNING_SEED = hashlib.sha256(b"scrumple-test-keys-signing|1").hexdigest()
SIGNING_KID = "test-keys-1"


def signer(seed: str = SIGNING_SEED, kid: str = SIGNING_KID) -> ResponseSigner:
    return ResponseSigner(Ed25519PrivateKey.from_private_bytes(bytes.fromhex(seed)), kid)


def jwks(*signers: ResponseSigner) -> str:
    """A JWKS (as `$SCRUMPLE_KEYS_TRUST` takes it) trusting `signers`."""
    return json.dumps({"keys": [s.jwk() for s in (signers or (signer(),))]})


TRUST = {TRUST_ENV: jwks()}


@dataclass
class Server:
    http: TestClient
    admin: dict[str, str]  # X-API-Key of a risk_admin gate key
    reader: dict[str, str]  # X-API-Key of an auditor (read-only) gate key
    gate: AgentGate
    calls: list[str]

    def client(
        self, base_url: str = URL, timeout: float = 3.0, *, api_key: str | None = None
    ) -> Client:
        """A Scrumple client whose requests go to the in-process app."""
        self.calls.append(base_url)
        # TestClient has httpx.Client's request API (mypy may see a different class).
        http = cast(httpx.Client, self.http)
        return Client(api_key=api_key, http_client=http, retry=NO_RETRY)

    def issue(self, account: str = "acme", plan: str = "growth") -> str:
        r = self.http.post("/v1/keys", json={"account": account, "plan": plan}, headers=self.admin)
        assert r.status_code == 201, r.text
        secret: str = r.json()["secret"]
        return secret


def make_server(limits: Limits | None = None) -> Generator[Server, None, None]:
    db = SQLiteStorage(":memory:")
    g = AgentGate(db, SteppingClock(T0, timedelta(milliseconds=1)))
    keys = ApiKeyService(db, params=FAST, permissions_for=key_permissions)

    def hdr(subject: str, role: str) -> dict[str, str]:
        _, tok = keys.create(subject, (), "local-admin", roles=[role])
        return {"X-API-Key": tok.get_secret_value()}

    app = create_app(g, auth=Authenticator(keys), limits=limits)
    with TestClient(app) as http:
        yield Server(http, hdr("ops-admin", "risk_admin"), hdr("auditor-1", "auditor"), g, [])
    db.close()


def failing_factory(exc: Exception) -> ClientFactory:
    """A client factory whose every request fails at the transport."""

    def handler(_req: httpx.Request) -> httpx.Response:
        raise exc

    def factory(base_url: str, timeout: float) -> Client:
        http = httpx.Client(base_url=base_url, transport=httpx.MockTransport(handler))
        return Client(http_client=http, retry=NO_RETRY)

    return factory
