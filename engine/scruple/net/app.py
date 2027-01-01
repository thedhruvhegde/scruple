"""Serving the network: alone (`create_net_app`, `from_env`) or inside the main app (`mount`)."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI

from scruple.api.edge import TrustedProxyMiddleware
from scruple.api.security_headers import SecurityHeadersMiddleware
from scruple.api.strict import install_validation_handler, reject_unknown_inputs
from scruple.auth import guard_route, public
from scruple.auth.authn import Authenticator
from scruple.auth.limits import Limits
from scruple.auth.middleware import AuthMiddleware
from scruple.jobs.queue import JobError, queue_for
from scruple.net.keys import Keyring
from scruple.net.routes import After, net_router
from scruple.net.schema import components
from scruple.net.service import Net
from scruple.net.webhooks import AfterWrite
from scruple.pay.client import clock
from scruple.version import package_version

if TYPE_CHECKING:
    from scruple.accounts.service import AccountService
    from scruple.settings import Settings
    from scruple.storage import Storage

SWEEP_S = 30.0


def open_net(
    storage: Storage,
    env: Mapping[str, str] | None = None,
    accounts: AccountService | None = None,
) -> tuple[Net, AfterWrite]:
    """The service over the engine's own database, with keys from the environment. Raises
    `PayError` without a good signing key, so nothing starts that cannot sign."""
    from scruple.integrations.runtime import Runtime
    from scruple.net.store import SqlDb

    db = SqlDb.of(storage)
    net = Net(db, Keyring.from_env(db, clock(), env), links=Runtime.from_env(env).links)
    try:
        queue = queue_for(storage)
    except JobError:  # a storage with no job queue sends no webhooks
        queue = None
    return net, AfterWrite(net, storage, queue, accounts)


def sweep_while_running(app: FastAPI, after: AfterWrite) -> None:
    """Run `after.sweep` every 30 seconds for as long as `app` serves. Several workers may all
    do this: each step is idempotent."""
    inner, stop = app.router.lifespan_context, threading.Event()

    def loop() -> None:
        while not stop.wait(SWEEP_S):
            after.sweep()

    @asynccontextmanager
    async def lifespan(app: Any) -> AsyncIterator[Any]:
        stop.clear()
        thread = threading.Thread(target=loop, name="net-sweep", daemon=True)
        thread.start()
        async with inner(app) as state:
            try:
                yield state
            finally:  # before the app shuts down, which closes the database
                stop.set()
                await asyncio.to_thread(thread.join, 10)

    app.router.lifespan_context = lifespan


def mount(app: FastAPI, storage: Storage, accounts: AccountService | None = None) -> None:
    """Add the network to the main app. Out of its OpenAPI schema, because the client SDKs are
    made from that; `docs/net/openapi.json` describes these routes."""
    net, after = open_net(storage, accounts=accounts)
    app.include_router(net_router(net, after), include_in_schema=False)
    sweep_while_running(app, after)
    app.state.shutdown_hooks.append(net.db.close)


def create_net_app(
    net: Net,
    auth: Authenticator,
    *,
    limits: Limits | None = None,
    after: After | None = None,
    settings: Settings | None = None,
) -> FastAPI:
    """The network alone, behind the same authentication, limits and headers as the main app."""
    app = FastAPI(
        title="Scrumple network",
        version=package_version(),
        description="One call before a payment: approve, hold or stop, with a signed receipt.",
        dependencies=[Depends(guard_route), Depends(reject_unknown_inputs)],
        openapi_url=None,
        docs_url=None,
        redoc_url=None,
    )
    app.add_middleware(
        AuthMiddleware,
        authenticator=auth,
        limits=limits or Limits(),
        unlimited=("/health",),
    )
    app.add_middleware(
        SecurityHeadersMiddleware, tls_terminated=settings is not None and settings.tls_terminated
    )
    if settings is not None:
        app.add_middleware(
            TrustedProxyMiddleware,
            header=settings.client_ip_header,
            hops=settings.forwarded_trusted_hops,
        )
    install_validation_handler(app)
    app.include_router(net_router(net, after))

    @app.get("/health", dependencies=[public()], include_in_schema=False)
    def health() -> dict[str, bool]:
        net.db.keys()
        return {"ok": True}

    @app.get("/openapi.json", dependencies=[public()], include_in_schema=False)
    def openapi() -> dict[str, Any]:
        return describe(app)

    return app


def describe(app: FastAPI) -> dict[str, Any]:
    """The OpenAPI document, with what each route accepts, needs and refuses."""
    from scruple.auth.deps import iter_routes, protection_of

    doc = dict(app.openapi())
    parts = {k: v for k, v in doc.get("components", {}).get("schemas", {}).items()
             if k not in ("HTTPValidationError", "ValidationError")}  # fmt: skip
    text = {"type": "string"}
    error = {"type": "object", "required": ["code", "message"],
             "properties": {"code": text, "message": text, "fix": text}}  # fmt: skip
    parts |= components() | {
        "Error": {"type": "object", "required": ["error"], "properties": {"error": error}}
    }
    doc["components"] = {
        "schemas": dict(sorted(parts.items())),
        "securitySchemes": {
            "key": {"type": "apiKey", "in": "header", "name": "X-API-Key"},
            "bearer": {"type": "http", "scheme": "bearer"},
        },
    }
    needs = {(m, r.path): protection_of(r)[0] for r in iter_routes(app) for m in r.methods}
    refusal = {"description": "Refused. `code` is stable, `fix` says what to do.",
               "content": {"application/json": {
                   "schema": {"$ref": "#/components/schemas/Error"}}}}  # fmt: skip
    for path, methods in doc["paths"].items():
        for method, route in methods.items():
            need = needs[method.upper(), path]
            route["responses"].pop("422", None)
            route["responses"]["4XX"] = refusal
            if need.permission is None:
                route["security"] = []
            else:
                route["security"] = [{"key": []}, {"bearer": []}]
                route["x-permission"] = need.permission.value
    return doc


def from_env() -> FastAPI:
    """For a real server: `uvicorn scruple.net.app:from_env --factory --workers 2`. Database,
    limits and sign-in come from the engine's settings, signing keys from the environment."""
    from scruple.auth.config import build_authenticator
    from scruple.integrations.api import integrations_router
    from scruple.service import AgentGate
    from scruple.settings import load_settings
    from scruple.storage import open_storage

    settings = load_settings()
    storage = open_storage(settings.database_dsn())
    net, after = open_net(storage)
    app = create_net_app(
        net,
        build_authenticator(settings, storage),
        limits=Limits.from_settings(settings, storage=storage),
        after=after,
        settings=settings,
    )
    app.include_router(  # where a tenant registers its webhook endpoints
        integrations_router(lambda t: AgentGate(storage.for_tenant(t)), after.queue),
        include_in_schema=False,
    )
    sweep_while_running(app, after)
    return app
