"""Merkle trees over receipts: one signature covers many records, and anyone can check one
record, or that nothing was removed, without seeing the rest.

Hashing follows RFC 6962: a leaf is SHA-256(0x00 || data), a node is
SHA-256(0x01 || left || right), and the empty tree is SHA-256 of nothing."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .model import PayError
from .receipt import GENESIS, Receipt, Signer, verify

try:
    import fcntl
except ImportError:  # Windows: nothing stops two writers there
    fcntl = None  # type: ignore[assignment]

BATCH_SCHEMA = "scrumple.batch/1"
HEAD_SCHEMA = "scrumple.log_head/1"

_sync = getattr(os, "fdatasync", os.fsync)  # not every system has fdatasync


def leaf_hash(data: bytes) -> bytes:
    return hashlib.sha256(b"\0" + data).digest()


def node_hash(left: bytes, right: bytes) -> bytes:
    return hashlib.sha256(b"\1" + left + right).digest()


def _split(n: int) -> int:
    """The largest power of two below n: where RFC 6962 divides a tree of n leaves."""
    return 1 << ((n - 1).bit_length() - 1)


class Tree:
    """An append-only tree of leaf hashes. Appending is O(1) on average; the root and both
    proofs are O(log n). It has no lock: hold your own if threads share one."""

    def __init__(self, leaves: Iterable[bytes] = ()) -> None:
        row = list(leaves)
        if any(len(x) != 32 for x in row):
            raise ValueError("a leaf hash is 32 bytes: use leaf_hash(data)")
        # _rows[k] holds the hash of every complete subtree of 2**k leaves, left to right
        self._rows = [row]
        while len(row) > 1:
            row = [node_hash(a, b) for a, b in zip(row[::2], row[1::2], strict=False)]
            self._rows.append(row)

    def __len__(self) -> int:
        return len(self._rows[0])

    def append(self, leaf: bytes) -> int:
        """Add one leaf hash and return its index."""
        if len(leaf) != 32:
            raise ValueError("a leaf hash is 32 bytes: use leaf_hash(data)")
        index, k = len(self), 0
        self._rows[0].append(leaf)
        while len(row := self._rows[k]) % 2 == 0:
            k += 1
            if k == len(self._rows):
                self._rows.append([])
            self._rows[k].append(node_hash(row[-2], row[-1]))
        return index

    def _size(self, size: int | None) -> int:
        size = len(self) if size is None else size
        if not 0 <= size <= len(self):
            raise ValueError(f"size {size} is outside this tree of {len(self)}")
        return size

    def _hash(self, lo: int, hi: int) -> bytes:
        """The root of leaves lo to hi, a range that RFC 6962 splitting can reach."""
        n = hi - lo
        if n & (n - 1) == 0:
            return self._rows[n.bit_length() - 1][lo // n]
        mid = lo + _split(n)
        return node_hash(self._hash(lo, mid), self._hash(mid, hi))

    def root(self, size: int | None = None) -> bytes:
        """The root now, or when the tree had `size` leaves."""
        size = self._size(size)
        return self._hash(0, size) if size else hashlib.sha256().digest()

    def inclusion(self, index: int, size: int | None = None) -> tuple[bytes, ...]:
        """The path that proves leaf `index` is in the tree of `size` leaves."""
        lo, hi = 0, self._size(size)
        if not 0 <= index < hi:
            raise ValueError(f"index {index} is outside a tree of {hi}")
        path = []
        while hi - lo > 1:
            mid = lo + _split(hi - lo)
            if index < mid:
                path.append(self._hash(mid, hi))
                hi = mid
            else:
                path.append(self._hash(lo, mid))
                lo = mid
        return tuple(reversed(path))

    def consistency(self, old: int, size: int | None = None) -> tuple[bytes, ...]:
        """The path that proves the first `old` leaves are unchanged at `size`."""
        lo, hi = 0, self._size(size)
        if not 0 <= old <= hi:
            raise ValueError(f"old size {old} is outside a tree of {hi}")
        if old in (0, hi):
            return ()
        path = []
        while hi != old:
            mid = lo + _split(hi - lo)
            if old <= mid:
                path.append(self._hash(mid, hi))
                hi = mid
            else:
                path.append(self._hash(lo, mid))
                lo = mid
        if lo:  # otherwise this subtree is the old root, which the checker already has
            path.append(self._hash(lo, hi))
        return tuple(reversed(path))


def _hashes(*xs: object) -> bool:
    return all(isinstance(x, bytes) and len(x) == 32 for x in xs)


def check_inclusion(leaf: bytes, index: int, size: int, path: Sequence[bytes], root: bytes) -> bool:
    """RFC 9162 section 2.1.3.2. False for anything malformed; never raises on bad values."""
    if type(index) is not int or type(size) is not int or not 0 <= index < size:
        return False
    if not _hashes(leaf, root, *path):
        return False
    at, last, h = index, size - 1, leaf
    for p in path:
        if last == 0:
            return False
        if at & 1 or at == last:
            h = node_hash(p, h)
            while at and not at & 1:
                at, last = at >> 1, last >> 1
        else:
            h = node_hash(h, p)
        at, last = at >> 1, last >> 1
    return last == 0 and hmac.compare_digest(h, root)


def check_consistency(
    old: int, size: int, old_root: bytes, root: bytes, path: Sequence[bytes]
) -> bool:
    """RFC 9162 section 2.1.4.2: True if the log of `size` still starts with the log of `old`."""
    if type(old) is not int or type(size) is not int or not 0 <= old <= size:
        return False
    if not _hashes(old_root, root, *path):
        return False
    if old in (0, size):
        before = root if old else hashlib.sha256().digest()
        return not path and old_root == before and (size > 0 or root == before)
    steps = list(path) if old & (old - 1) else [old_root, *path]
    if not steps:
        return False
    at, last = old - 1, size - 1
    while at & 1:
        at, last = at >> 1, last >> 1
    was = now = steps[0]
    for p in steps[1:]:
        if last == 0:
            return False
        if at & 1 or at == last:
            was, now = node_hash(p, was), node_hash(p, now)
            while at and not at & 1:
                at, last = at >> 1, last >> 1
        else:
            now = node_hash(now, p)
        at, last = at >> 1, last >> 1
    return last == 0 and was == old_root and now == root


def sign_head(signer: Signer, log: str, tree: Tree, at: int) -> Receipt:
    """{schema, log, size, root (hex), at}, signed. Check it with `receipt.verify`."""
    size = len(tree)
    return signer.sign(
        {"schema": HEAD_SCHEMA, "log": log, "size": size, "root": tree.root(size).hex(), "at": at}
    )


@dataclass(frozen=True, slots=True)
class Proof:
    """Everything a stranger needs to check one record, with only the public key. `head` is
    a batch head or a log head from `sign_head`."""

    record: bytes
    index: int  # within the tree that `head` signs
    path: tuple[bytes, ...]
    head: Receipt

    def to_dict(self) -> dict[str, Any]:
        """As JSON to send: `check_proof` takes it as it is. `record` is text in which each
        character is one byte (Latin-1); hashes are hex."""
        return {"record": self.record.decode("latin-1"), "index": self.index,
                "path": [h.hex() for h in self.path], "head": self.head.to_dict()}  # fmt: skip


@dataclass(frozen=True, slots=True)
class Batch:
    """Records signed together. `head.body` holds schema, log, seq, prev, first, size, root
    and at. `prev` is the digest of the batch before, so `receipt.verify_chain` checks a
    run of heads as it is."""

    head: Receipt
    records: tuple[bytes, ...]

    def proof(self, position: int) -> Proof:
        """`position` counts from the start of the log, not of the batch."""
        index = position - self.head.body["first"]
        path = Tree(map(leaf_hash, self.records)).inclusion(index)
        return Proof(self.records[index], index, path, self.head)


def check_proof(proof: Proof | Mapping[str, Any], public: str) -> bool:
    """True if the owner of `public` signed a tree that holds this record at this place.
    Takes a `Proof` or its JSON form, from anyone: False for whatever is malformed."""
    try:
        p = proof.to_dict() if isinstance(proof, Proof) else proof
        body = p["head"]["body"]
        return (
            verify(p["head"], public)
            and body["schema"] in (BATCH_SCHEMA, HEAD_SCHEMA)
            and check_inclusion(
                leaf_hash(p["record"].encode("latin-1")), p["index"], body["size"],
                [bytes.fromhex(h) for h in p["path"]], bytes.fromhex(body["root"]),
            )
        )  # fmt: skip
    except (KeyError, TypeError, ValueError, AttributeError, RecursionError):
        return False


class Batcher:
    """Collects records and signs them in batches. One thread may `append` (or several under
    the caller's own lock) while another calls `flush`.

    Each Batcher starts a new log at position 0. After a restart, give it a new log name."""

    def __init__(
        self, signer: Signer, log: str, sink: Callable[[Batch], None] | None = None
    ) -> None:
        self._signer, self._log, self._sink = signer, log, sink
        self._waiting: list[bytes] = []
        self._next = self._sent = 0  # records appended, and records the sink has taken
        self._lock = threading.Lock()  # held by flush, never by append
        self._seq, self._first, self._prev = 0, 0, GENESIS
        self._unsent: Batch | None = None

    @property
    def waiting(self) -> int:
        """Records that the sink has not taken yet. They are only in memory."""
        return self._next - self._sent

    def append(self, record: bytes) -> int:
        """Keep one record for the next batch and return its position in the log."""
        position = self._next
        self._waiting.append(record)
        self._next = position + 1
        return position

    def flush(self, now: int) -> Batch | None:
        """Sign what is waiting, pass it to the sink, and return it. None if nothing was.

        If the sink raises, so does this, and the next call offers the same batch again
        before it signs another. So when `flush` returns, the sink has taken every record
        appended before the call."""
        with self._lock:
            done = self._send()
            # The list is trimmed in place: swapping it for a new one could lose a record
            # from an append that had already picked up the old list.
            if records := tuple(self._waiting):
                root = Tree(map(leaf_hash, records)).root()
                head = self._signer.sign(
                    {"schema": BATCH_SCHEMA, "log": self._log, "seq": self._seq,
                     "prev": self._prev, "first": self._first, "size": len(records),
                     "root": root.hex(), "at": now}
                )  # fmt: skip
                self._unsent = Batch(head, records)
                self._seq, self._first = self._seq + 1, self._first + len(records)
                self._prev = head.digest
                del self._waiting[: len(records)]
                done = self._send()
            return done

    def _send(self) -> Batch | None:
        batch = self._unsent
        if batch is not None and self._sink is not None:
            self._sink(batch)
        self._unsent, self._sent = None, self._first
        return batch


class FileSink:
    """Appends each batch to a file and forces it to disk before returning. One JSON object
    per line: the head's body, kid and signature, and `records` as text in which each
    character is one byte (Latin-1), so any bytes fit and plain JSON records stay readable.

    One writer per file: a second one is refused with `log_open`, because it would cut off
    what the first one wrote. The next write cuts off a last line that a crash left unfinished.
    A file that is not a log is refused with `not_a_log`."""

    def __init__(self, path: Path) -> None:
        self._fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(self._fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._end = _whole(path)  # where the last whole line ends
        except BlockingIOError as e:
            os.close(self._fd)
            raise PayError("log_open", f"Another process is writing to {path}") from e
        except PayError:
            os.close(self._fd)
            raise
        if hasattr(os, "O_DIRECTORY"):  # so that a new file's name survives a crash too
            parent = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)

    def __call__(self, batch: Batch) -> None:
        line = {**batch.head.to_dict(), "records": [r.decode("latin-1") for r in batch.records]}
        data = json.dumps(line, separators=(",", ":")).encode() + b"\n"
        if os.fstat(self._fd).st_size != self._end:  # left by a crash or a failed write
            os.ftruncate(self._fd, self._end)
        rest = memoryview(data)
        while rest:
            rest = rest[os.write(self._fd, rest) :]
        _sync(self._fd)
        self._end += len(data)

    def close(self) -> None:
        os.close(self._fd)


def _whole(path: Path) -> int:
    """How many bytes come before an unfinished last line."""
    end, start = 0, b'{"body":{'
    with path.open("rb") as f:
        if not start.startswith(f.read(len(start))):
            raise PayError("not_a_log", f"{path} holds something else, and was left alone")
        f.seek(0)
        for line in f:
            end += len(line) if line.endswith(b"\n") else 0
    return end


def read_batches(path: Path) -> tuple[Batch, ...]:
    """Every whole batch in the file. A torn last line from a crash is left out; damage
    anywhere else, or records that do not match their root, raises `ValueError`. Signatures
    are not checked here: pass the heads of one log to `receipt.verify_chain`."""
    out = []
    with path.open("rb") as f:
        for n, line in enumerate(f, 1):
            if not line.endswith(b"\n"):
                break
            try:
                d = json.loads(line)
                records = tuple(r.encode("latin-1") for r in d["records"])
                batch = Batch(Receipt(d["body"], d["kid"], d["signature"]), records)
                root, size = batch.head.body["root"], batch.head.body["size"]
            except (ValueError, KeyError, TypeError, AttributeError) as e:
                raise ValueError(f"{path} line {n} is damaged") from e
            if size != len(records) or root != Tree(map(leaf_hash, records)).root().hex():
                raise ValueError(f"{path} line {n}: the records do not match their signed root")
            out.append(batch)
    return tuple(out)
