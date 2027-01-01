"""`local`: a `Scrumple` that remembers, with nothing to install or sign up for."""

from __future__ import annotations

import os
from collections.abc import Sequence
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from .. import Facts, Mandate, Scrumple, Signer, SqliteStore
from ..model import Mode


def local(
    mandate: Mandate,
    *,
    facts: Sequence[Facts] = (),
    mode: Mode = "watch",
    home: str | os.PathLike[str] = ".scrumple",
) -> Scrumple:
    """Budgets, approvals and receipts live in one SQLite file in `home`, so they survive a
    restart and are shared by every process on this machine that uses the same folder. The
    key that signs the receipts is in `home` too: it is a sandbox key, so a receipt shows
    nobody changed it since, not who you are."""
    folder = Path(home)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return Scrumple(mandate, facts=facts, mode=mode, signer=Signer(_key(folder / "sandbox.key")),
                    store=SqliteStore(folder / "payments.db"))  # fmt: skip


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
