"""`local`: a `Scrumple` that remembers, with nothing to install or sign up for."""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .. import Facts, Mandate, Result, Scrumple, Signer, SqliteStore, money
from ..model import Mode

log = logging.getLogger("scrumple")


def local(
    mandate: Mandate,
    *,
    facts: Sequence[Facts] = (),
    mode: Mode,
    home: str | os.PathLike[str] = ".scrumple",
) -> Scrumple:
    """`mode="watch"` lets every payment through and records what it would have done;
    `"enforce"` acts on it. There is no default, because only one of them protects you.

    Budgets, approvals and receipts live in one SQLite file in `home`, so they survive a
    restart and are shared by every process on this machine that uses the same folder. The
    key that signs the receipts is in `home` too. It is a sandbox key: whoever can write to the
    folder can sign, and a receipt does not show who you are."""
    folder = Path(home)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return Scrumple(mandate, facts=facts, mode=mode, signer=Signer(_key(folder / "sandbox.key")),
                    store=SqliteStore(folder / "payments.db"), on_result=_tell)  # fmt: skip


def _tell(r: Result) -> None:
    """Say on the program's own log what was stopped, or would have been."""
    d, i = r.decision, r.intent
    if not d.approved:
        what = f"{money(i.amount_minor, i.currency, i.scale)} to {i.payee}"
        went = " Watch mode let it through." if r.outcome else ""
        log.warning("scrumple: %s %s. %s.%s", d.verdict, what, ". ".join(d.reasons), went)


def _key(path: Path) -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(secret(path, 32))


def secret(path: Path, size: int) -> bytes:
    """The random bytes in `path`, made on first use. Two processes starting at once must end
    with the same ones, so the file appears whole or not at all."""
    if not path.exists():
        mine = path.with_name(f"{path.name}.{os.getpid()}.{os.urandom(4).hex()}")
        with os.fdopen(os.open(mine, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(os.urandom(size))
        try:
            os.link(mine, path)
        except FileExistsError:
            pass
        finally:
            mine.unlink()
    return path.read_bytes()
