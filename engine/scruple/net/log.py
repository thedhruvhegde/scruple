"""The transparency log: one Merkle tree per tenant over its receipt digests, in order.

A signed head fixes everything before it. Keep one, and a later consistency proof shows that
nothing was removed or changed since, without trusting us or reading the receipts. The
functions that check both proofs are in `check.py`, with everything an outsider runs."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass, field
from threading import Lock
from typing import Any

from scruple.pay import PayError
from scruple.pay.log import HEAD_SCHEMA, Tree

from .check import leaf
from .keys import Keyring
from .model import Tx


@dataclass
class _Cached:
    tree: Tree = field(default_factory=Tree)
    leaves: list[bytes] = field(default_factory=list)
    lock: Lock = field(default_factory=Lock)


class Log:
    """Trees are a cache in memory; the receipts in the database are the log."""

    def __init__(self, keys: Keyring, tenants: int = 256) -> None:
        self._keys, self._most = keys, tenants
        self._cache: OrderedDict[str, _Cached] = OrderedDict()
        self._lock = Lock()

    def head(self, tx: Tx, at: int) -> dict[str, Any]:
        tree, size = self._tree(tx)
        return self._head(tx.tenant, tree, size, at)

    def proof(self, tx: Tx, digest: str, at: int) -> dict[str, Any]:
        """That this receipt is in the log under a head signed now."""
        receipt = tx.receipt(digest)
        if receipt is None:
            raise PayError("not_found", "No receipt has this digest")
        tree, size = self._tree(tx)
        index = int(receipt.body["seq"])
        return {"digest": digest, "index": index, "size": size,
                "path": [h.hex() for h in tree.inclusion(index, size)],
                "head": self._head(tx.tenant, tree, size, at)}  # fmt: skip

    def consistency(self, tx: Tx, old: int, at: int) -> dict[str, Any]:
        """That the log of size `old` is the start of the log now."""
        tree, size = self._tree(tx)
        if not 0 <= old <= size:
            raise PayError("bad_size", f"The log has {size} receipts; ask for 0 to {size}")
        return {"old": old, "size": size, "path": [h.hex() for h in tree.consistency(old, size)],
                "head": self._head(tx.tenant, tree, size, at)}  # fmt: skip

    def _head(self, tenant: str, tree: Tree, size: int, at: int) -> dict[str, Any]:
        root = tree.root(size).hex()
        body = {"schema": HEAD_SCHEMA, "log": tenant, "size": size, "root": root, "at": at}
        return self._keys.signer.sign(body).to_dict()

    def _tree(self, tx: Tx) -> tuple[Tree, int]:
        """A tree holding at least this transaction's receipts, and how many those are.

        The tree may hold more: a later transaction read further, or one that read its own
        receipts was rolled back. Each digest covers the one before, so one equal leaf means
        that all before it are equal, and one different leaf means starting again."""
        with self._lock:
            c = self._cache.setdefault(tx.tenant, _Cached())
            self._cache.move_to_end(tx.tenant)
            while len(self._cache) > self._most:
                self._cache.popitem(last=False)
        size = tx.receipt_count()
        with c.lock:
            shared = min(size, len(c.leaves))
            if shared and leaf(tx.receipt_digests(shared - 1, 1)[0]) != c.leaves[shared - 1]:
                c.tree, c.leaves = Tree(), []
            while len(c.leaves) < size:
                for d in tx.receipt_digests(len(c.leaves), min(size - len(c.leaves), 10_000)):
                    c.leaves.append(leaf(d))
                    c.tree.append(c.leaves[-1])
            return c.tree, size
