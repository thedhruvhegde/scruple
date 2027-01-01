"""`MemoryDb`: the network's storage in plain dicts, for tests. It keeps the same promises as
`scruple.net.store`, and `db_contract.py` checks both."""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import replace
from typing import Any

from scruple.net.model import Body, Doc, Kind, PublicKey, Tx
from scruple.pay import Approval, MemoryStore, Receipt, Spend, plain
from scruple.storage import ImmutableHistoryError


class MemoryTx(MemoryStore):
    def __init__(self, tenant: str) -> None:
        super().__init__()
        self.tenant = tenant
        self.writing = False
        self._docs: dict[tuple[str, str], list[Doc]] = {}
        self._once: dict[tuple[str, str], str] = {}
        self._seq = 0

    def _may_write(self) -> None:
        if not self.writing:
            raise ImmutableHistoryError("this transaction only reads")

    def put(
        self, kind: Kind, id: str, body: Body, *, at: int, by: str, state: str = "", ref: str = ""
    ) -> Doc:
        self._may_write()
        self._seq += 1
        past = self._docs.setdefault((kind, id), [])
        past.append(Doc(kind, id, len(past) + 1, self._seq, plain(body), at, by, state, ref))
        return past[-1]

    def doc(self, kind: Kind, id: str) -> Doc | None:
        past = self._docs.get((kind, id))
        return past[-1] if past else None

    def docs(
        self,
        kind: Kind,
        *,
        state: str | None = None,
        ref: str | None = None,
        after: int = 0,
        limit: int = 100,
    ) -> list[Doc]:
        last = (v[-1] for (k, _), v in self._docs.items() if k == kind)
        found = [d for d in last if d.seq > after and state in (None, d.state)
                 and ref in (None, d.ref)]  # fmt: skip
        return sorted(found, key=lambda d: d.seq)[:limit]

    def once(self, purpose: str, key: str, value: str, at: int) -> str:
        self._may_write()
        return self._once.setdefault((purpose, key), value)

    def reserve(self, *args: Any, **k: Any) -> Spend:
        self._may_write()
        return super().reserve(*args, **k)

    def _change(self, *args: Any) -> Spend:
        self._may_write()
        return super()._change(*args)

    def approve(self, approval: Approval) -> None:
        a = approval
        self.put("approval", a.intent_digest, plain(a), at=a.at, by=a.by)
        super().approve(a)

    def append(self, make: Callable[[int, str], Receipt]) -> Receipt:
        self._may_write()

        def checked(seq: int, prev: str) -> Receipt:
            r = make(seq, prev)
            if [r.body.get(k) for k in ("seq", "prev", "tenant")] != [seq, prev, self.tenant]:
                raise ValueError("this receipt does not belong at the end of this tenant's chain")
            return r

        return super().append(checked)

    def receipt_count(self) -> int:
        return len(self._chain)

    def receipt(self, digest: str) -> Receipt | None:
        return next((r for r in self._chain if r.digest == digest), None)

    def receipt_digests(self, start: int, limit: int = 10_000) -> Sequence[str]:
        return [r.digest for r in self._chain[start : start + limit]]


def _copy(x: Any) -> Any:
    if isinstance(x, dict):
        return {k: _copy(v) for k, v in x.items()}
    return [_copy(v) for v in x] if isinstance(x, list) else x


class MemoryDb:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._tx: dict[str, MemoryTx] = {}
        self._keys: dict[str, PublicKey] = {}

    def begin(self, tenant: str, *, write: bool = True) -> AbstractContextManager[Tx]:
        return self._begin(tenant, write)

    @contextmanager
    def _begin(self, tenant: str, write: bool) -> Iterator[Tx]:
        with self._lock:
            tx = self._tx.get(tenant) or MemoryTx(tenant)
            before = {k: _copy(v) for k, v in vars(tx).items()}
            tx.writing = write
            try:
                yield tx
            except BaseException:
                vars(tx).update(before)
                raise
            if write:
                self._tx[tenant] = tx

    def tenants(self) -> list[str]:
        return sorted(self._tx)

    def keys(self) -> list[PublicKey]:
        return list(self._keys.values())

    def add_key(self, kid: str, public: str, at: int) -> None:
        self._keys.setdefault(kid, PublicKey(kid, public, at))

    def retire_key(self, kid: str, at: int) -> None:
        if (k := self._keys.get(kid)) and k.retired_at is None:
            self._keys[kid] = replace(k, retired_at=at)

    def close(self) -> None:
        pass
