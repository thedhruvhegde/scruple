"""`python -m scruple.net.demo`: two companies and a payment provider, over real HTTP.

Birch lets an agent buy from Oak. Oak signs what is in the cart. The provider moves the money
only if the receipt covers the payment, which it checks without asking the service. Birch,
Oak, the provider, the bank and the money are made up; the service and its proofs are real."""

from __future__ import annotations

import json
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from scruple.pay import Intent, Line, Signer, Speaker, Subject, Term, money, plain
from scruple.pay.client import clock
from scruple.pay.statement import sign

from .check import Payment, check, verify_consistency, verify_proof
from .cli import JOBS

PAYER, DAY = "birch", 86_400_000
ACCOUNT, OTHER = "021000021-998877", "026009593-112233"
AGENT = JOBS["agent"][0]


class RefusedError(Exception):
    def __init__(self, status: int, body: Any) -> None:
        super().__init__(f"{status} {body}")
        self.status, self.body = status, body


def call(url: str, method: str, path: str, body: Any = None, key: str | None = None) -> Any:
    data = None if body is None else json.dumps(plain(body)).encode()
    headers = {"Content-Type": "application/json"} | ({"X-API-Key": key} if key else {})
    try:
        with urlopen(Request(url + path, data, headers, method=method), timeout=10) as r:  # noqa: S310
            return json.load(r)
    except HTTPError as e:
        raise RefusedError(e.code, json.load(e)) from None


def story(url: str, keys: Mapping[str, str], say: Callable[[str], None] = print) -> dict[str, Any]:
    """The whole demonstration against a running service. `keys`: one API key per role."""

    def api(role: str, method: str, path: str, body: Any = None) -> Any:
        return call(url, method, path, body, keys.get(role))

    now, oak = clock(), Signer()
    out: dict[str, Any] = {}

    say("1. Birch writes down what its agent may do, and what it knows about Oak")
    api("risk_admin", "PUT", "/v1/mandates/office", {
        "principal": "Birch Ltd", "agent": AGENT, "currency": "USD",
        "per_payment_minor": 500_000, "total_minor": 1_000_000, "ask_over_minor": 100_000,
        "valid_from": now - DAY, "valid_until": now + 30 * DAY})  # fmt: skip
    api("records", "PUT", "/v1/records/payee/oak", {"name": "Oak Furniture", "accounts": [
        {"id": ACCOUNT, "verified_at": now - 90 * DAY, "how": "known_contact"}]})  # fmt: skip
    speaker = Speaker(oak.public, "record", ("amount", "currency", "item", "quantity"), ("oak",),
                      name="Oak checkout")  # fmt: skip
    api("risk_admin", "PUT", f"/v1/trust/{oak.kid}", speaker)

    def ask(id: str, amount: int, item: str, account: str = ACCOUNT) -> tuple[Intent, Any]:
        """Oak signs the cart, then Birch's agent asks before it pays."""
        cart = (Term("amount", "is", amount, "payee"), Term("item", "is", item, "payee"))
        signed = sign(oak, Subject("intent", id), cart, now=clock(), audience=PAYER)
        call(url, "POST", "/v1/statements", {"payer": PAYER, "statement": signed})
        intent = Intent(id, AGENT, "office", amount, "USD", "oak", account, "ach",
                        reference=f"cart-{id}", lines=(Line(item),))  # fmt: skip
        answer = api("agent", "POST", "/v1/authorizations", {"intent": intent})
        why = "; ".join(problems(answer)) or "everything agrees"
        say(f"   {item}, {money(amount, 'USD')}: {answer['status']} ({why})")
        out[id] = answer["status"]
        return intent, answer

    say("2. Oak signs each cart with its own key, and the agent asks before it pays")
    chairs, yes = ask("chairs", 4_200, "two chairs")
    desks, held = ask("desks", 185_000, "three desks")
    ask("lamp", 3_000, "one lamp", OTHER)  # an email gave the agent a new account for Oak

    say("3. The agent cannot approve its own payment. Dana can")
    hold = f"/v1/holds/{held['hold']['id']}/approve"
    try:
        api("agent", "POST", hold, {})
    except RefusedError as e:
        out["agent approves"] = e.status
        say(f"   the agent tries: refused with {e.status}")
    out["dana approves"] = api("approver", "POST", hold, {"note": "For the new office"})["state"]
    again = api("agent", "POST", "/v1/authorizations", {"intent": desks})
    out["desks again"] = again["status"]
    say(f"   Dana approves, and the agent asks again: {again['status']}")

    say("4. The provider checks the receipt itself. It has only the public keys")
    jwks, seen = call(url, "GET", "/.well-known/jwks.json"), set[str]()

    def used(key: str) -> bool:
        """A real provider does this with one insert into a table with a unique key."""
        before = len(seen)
        seen.add(key)
        return len(seen) == before

    due = Payment(PAYER, 4_200, "USD", "oak", ACCOUNT, "ach")
    for name, payment in (
        ("to another account", replace(due, account=OTHER)),
        ("as approved", due),
        ("the same one again", due),
    ):
        c = check(yes["receipt"], chairs, payment, jwks, now=clock(), used=used)
        out[name] = c.ok
        say(f"   {name}: {'accepted' if c.ok else 'refused'} {'; '.join(c.reasons)}".rstrip())

    say("5. The bank took more than was approved")
    kept = api("approver", "GET", "/v1/log/head")
    done = {"intent": "chairs", "status": "succeeded", "amount_minor": 4_200, "currency": "USD",
            "rail_ref": "ach-1", "at": clock()}  # fmt: skip
    api("agent", "POST", "/v1/authorizations/chairs/outcome", done)
    line = {"id": "line-1", "amount_minor": 5_700, "currency": "USD", "at": clock(),
            "rail_ref": "ach-1", "payee": "oak"}  # fmt: skip
    api("bank_feed", "POST", "/v1/bank_entries", {"entries": [line]})
    found = api("approver", "GET", "/v1/differences")["items"]
    out["differences"] = [d["kind"] for d in found]
    for d in found:
        say(f"   {d['text']}")

    say("6. Birch hands over two proofs. With the public keys alone, anyone can check them")
    digest = check(yes["receipt"], chairs, due, jwks, now=clock()).digest
    proof = api("approver", "GET", f"/v1/log/proof/{digest}")
    size = kept["body"]["size"]
    later = api("approver", "GET", f"/v1/log/consistency?old={size}")
    out["in the log"] = verify_proof(proof, jwks)
    out["log only grew"] = verify_consistency(kept, later, jwks)
    say(f"   the first receipt is number {proof['index'] + 1} of {proof['size']}: "
        f"{'proved' if out['in the log'] else 'NOT PROVED'}")  # fmt: skip
    say(f"   the first {size} receipts are still there, unchanged: "
        f"{'proved' if out['log only grew'] else 'NOT PROVED'}")  # fmt: skip
    return out


def problems(answer: Mapping[str, Any]) -> list[str]:
    return [f["text"] for f in answer["decision"]["findings"]
            if f["result"] in ("fail", "conflict", "missing")]  # fmt: skip


@contextmanager
def service(folder: Path, payer: str = PAYER) -> Iterator[tuple[str, dict[str, str]]]:
    """A throwaway service on a free port, with one API key per role for `payer`."""
    import uvicorn

    from scruple.auth.authn import Authenticator
    from scruple.auth.config import key_service
    from scruple.settings import Settings
    from scruple.storage import open_storage

    from .app import create_net_app, open_net
    from .cli import local_keys

    storage = open_storage(f"sqlite:///{folder / 'demo.db'}")
    api_keys = key_service(Settings(), storage)
    keys = {role: api_keys.create(name, [], "demo", tenant=payer, roles=[role])[1]
            .get_secret_value() for role, (name, _) in JOBS.items()}  # fmt: skip
    net, after = open_net(storage, local_keys(folder / "signing.keys"))
    app = create_net_app(net, Authenticator(api_keys), after=after)
    server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="warning", access_log=False))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        while not server.started:
            if not thread.is_alive():
                raise RuntimeError("the service did not start")
            time.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}", keys
    finally:
        server.should_exit = True
        thread.join()
        storage.close()


def main() -> None:
    with tempfile.TemporaryDirectory() as folder, service(Path(folder)) as (url, keys):
        story(url, keys)


if __name__ == "__main__":
    main()
