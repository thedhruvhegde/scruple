"""The Merkle log: RFC 6962 hashing, proofs that cannot be bent, batches that never lose a
record, and a file that survives a crash."""

from __future__ import annotations

import hashlib
import json
import sys
import threading
from dataclasses import replace
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from scruple.pay.log import (
    Batch,
    Batcher,
    FileSink,
    Proof,
    Tree,
    check_consistency,
    check_inclusion,
    check_proof,
    leaf_hash,
    node_hash,
    read_batches,
    sign_head,
)
from scruple.pay.model import PayError
from scruple.pay.receipt import Signer, verify, verify_chain

KEY = Signer.from_seed(b"log")
OTHER = Signer.from_seed(b"other")
# The eight leaves and roots used by the Certificate Transparency reference tests.
CT_LEAVES = ["", "00", "10", "2021", "3031", "40414243", "5051525354555657",
             "606162636465666768696a6b6c6d6e6f"]  # fmt: skip
CT_ROOTS = [
    "6e340b9cffb37a989ca544e6bb780a2c78901d3fb33738768511a30617afa01d",
    "fac54203e7cc696cf0dfcb42c92a1d9dbaf70ad9e621f4bd8d98662f00e3c125",
    "aeb6bcfe274b70a14fb067a5e5578264db0fa9b51af5e0ba159158f329e06e77",
    "d37ee418976dd95753c1c73862b9398fa2a2cf9b4ff0fdfe8b30cd95209614b7",
    "4e3bbb1f7b478dcfe71fb631631519a3bca12c9aefca1612bfce4c13a86264d4",
    "76e67dadbcdf1e10e1b74ddc608abd2f98dfb16fbce75277b5232a127f2087ef",
    "ddb89be403809e325750d3d263cd78929c2942b7942a34b77e122c9594a74c8c",
    "5dc9da79a70659a9ad559cb701ded9a2ab9d823aad2f4960cfe370eff4604328",
]


def slow_root(d: list[bytes]) -> bytes:
    """RFC 6962 section 2.1, as written."""
    if not d:
        return hashlib.sha256(b"").digest()
    if len(d) == 1:
        return d[0]
    k = 1
    while k * 2 < len(d):
        k *= 2
    return node_hash(slow_root(d[:k]), slow_root(d[k:]))


def leaves(n: int) -> list[bytes]:
    return [leaf_hash(str(i).encode()) for i in range(n)]


def test_known_vectors() -> None:
    t = Tree()
    assert t.root().hex() == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    for n, (data, root) in enumerate(zip(CT_LEAVES, CT_ROOTS, strict=True)):
        assert t.append(leaf_hash(bytes.fromhex(data))) == n
        assert t.root().hex() == root


def test_every_proof_up_to_70_leaves() -> None:
    d = leaves(70)
    grown, built = Tree(), Tree(d)
    for leaf in d:
        grown.append(leaf)
    roots = [slow_root(d[:n]) for n in range(71)]
    for size in range(71):
        assert grown.root(size) == built.root(size) == roots[size]
        for i in range(size):
            path = built.inclusion(i, size)
            assert path == grown.inclusion(i, size)
            assert check_inclusion(d[i], i, size, path, roots[size])
            assert not check_inclusion(d[i], (i + 1) % size, size, path, roots[size]) or size == 1
        for old in range(size + 1):
            path = built.consistency(old, size)
            assert check_consistency(old, size, roots[old], roots[size], path)


def test_bad_sizes_are_refused() -> None:
    t = Tree(leaves(5))
    for bad in (lambda: t.root(6), lambda: t.root(-1), lambda: t.inclusion(5),
                lambda: t.inclusion(-1), lambda: t.inclusion(3, 3), lambda: t.consistency(6),
                lambda: t.consistency(4, 3), lambda: t.append(b"short"),
                lambda: Tree([b"short"])):  # fmt: skip
        with pytest.raises(ValueError):
            bad()


@given(st.integers(2, 200), st.data())
def test_a_bent_proof_never_passes(size: int, data: st.DataObject) -> None:
    d = leaves(size)
    t = Tree(d)
    i = data.draw(st.integers(0, size - 1))
    old = data.draw(st.integers(1, size - 1))
    inc, con = list(t.inclusion(i)), list(t.consistency(old))
    at = data.draw(st.integers(0, len(inc) - 1))
    root, old_root = t.root(), t.root(old)
    bent: list[list[bytes]] = [
        inc[:at] + inc[at + 1 :],
        [*inc, d[0]],
        [*inc[:at], bytes(32), *inc[at + 1 :]],
        [*inc[:at], inc[at][:31], *inc[at + 1 :]],
        [],
    ]
    assert not any(check_inclusion(d[i], i, size, p, root) for p in bent)
    assert not check_inclusion(leaf_hash(b"x"), i, size, inc, root)
    at = data.draw(st.integers(0, len(con) - 1))
    for p in (con[:at] + con[at + 1 :], [*con, d[0]], [*con[:at], bytes(32), *con[at + 1 :]]):
        assert not check_consistency(old, size, old_root, root, p)
    assert not check_consistency(old, size, bytes(32), root, con)
    assert not check_consistency(old, size, old_root, bytes(32), con)


def test_malformed_input_is_false_not_an_error() -> None:
    d = leaves(3)
    t = Tree(d)
    r, path = t.root(), t.inclusion(1)
    assert check_inclusion(d[1], 1, 3, path, r)
    for index, size in ((-1, 3), (3, 3), (1, 0), (1, -3), (True, 3), ("1", 3), (1, None)):
        assert not check_inclusion(d[1], index, size, path, r)  # type: ignore[arg-type]
        assert not check_consistency(index, size, r, r, path)  # type: ignore[arg-type]
    assert not check_inclusion(d[1], 1, 3, ["a" * 32], r)  # type: ignore[list-item]
    assert not check_inclusion(d[1], 1, 3, path, r[:31])
    empty = Tree().root()
    assert check_consistency(0, 0, empty, empty, ())
    assert check_consistency(0, 3, empty, r, ())
    assert check_consistency(3, 3, r, r, ())
    assert not check_consistency(0, 3, r, r, ())
    assert not check_consistency(0, 0, empty, r, ())
    assert not check_consistency(3, 3, r, empty, ())
    assert not check_consistency(3, 3, r, r, path)
    assert not check_consistency(3, 4, r, r, ())


def test_a_signed_head_proves_a_receipt() -> None:
    """Team B's use: the record is the 32 raw bytes of a receipt digest."""
    digests = [KEY.sign({"n": n}).digest for n in range(9)]
    t = Tree(leaf_hash(bytes.fromhex(x)) for x in digests)
    head = sign_head(KEY, "acme", t, 7)
    assert verify(head, KEY.public)
    assert head.body == {"schema": "scrumple.log_head/1", "log": "acme", "size": 9,
                         "root": t.root().hex(), "at": 7}  # fmt: skip
    p = Proof(bytes.fromhex(digests[4]), 4, t.inclusion(4), head)
    assert check_proof(p, KEY.public)
    assert not check_proof(p, OTHER.public)


def test_batches_chain_and_prove_every_record() -> None:
    got: list[Batch] = []
    b = Batcher(KEY, "h1", got.append)
    assert b.flush(1) is None
    assert [b.append(f"r{i}".encode()) for i in range(5)] == [0, 1, 2, 3, 4]
    assert b.flush(2) is got[0]
    assert b.append(b"r5") == 5
    b.flush(3)
    assert [(x.head.body["first"], x.head.body["size"]) for x in got] == [(0, 5), (5, 1)]
    assert verify_chain([x.head for x in got], KEY.public) is None
    assert verify_chain([got[1].head], KEY.public) == 0
    for batch, positions in zip(got, (range(5), range(5, 6)), strict=True):
        for n in positions:
            p = batch.proof(n)
            assert p.record == f"r{n}".encode()
            assert check_proof(p, KEY.public)
            assert not check_proof(p, OTHER.public)
            assert not check_proof(replace(p, record=b"r9"), KEY.public)
            sent = json.loads(json.dumps(p.to_dict()))
            assert check_proof(sent, KEY.public)
            assert not check_proof({**sent, "index": p.index + 1}, KEY.public)
    for outside in (4, 6, -1):
        with pytest.raises(ValueError):
            got[1].proof(outside)


@pytest.mark.parametrize(
    "body",
    [
        {"schema": "scrumple.receipt/1", "size": 1, "root": leaf_hash(b"r").hex()},
        {"schema": "scrumple.batch/1", "size": 1, "root": "zz"},
        {"schema": "scrumple.batch/1", "size": 1, "root": 7},
        {"schema": "scrumple.batch/1", "root": leaf_hash(b"r").hex()},
    ],
)
def test_only_a_well_formed_head_counts(body: dict[str, object]) -> None:
    assert not check_proof(Proof(b"r", 0, (), KEY.sign(body)), KEY.public)


def test_a_malformed_proof_from_a_stranger_is_false() -> None:
    deep: list[object] = []
    for _ in range(100_000):
        deep = [deep]
    good = Proof(b"r", 0, (), sign_head(KEY, "x", Tree([leaf_hash(b"r")]), 1)).to_dict()
    assert check_proof(good, KEY.public)
    bad: list[dict[str, object]] = [
        {}, {**good, "head": None}, {**good, "record": 7}, {**good, "record": "\u20ac"},
        {**good, "path": ["zz"]}, {**good, "path": None}, {**good, "index": "0"},
        {**good, "head": {**good["head"], "body": {"schema": deep}}},
        {**good, "head": {**good["head"], "signature": "!"}},
    ]  # fmt: skip
    assert not any(check_proof(p, KEY.public) for p in bad)


def test_a_failed_sink_gets_the_same_batch_again() -> None:
    offered: list[Batch] = []
    taken: list[Batch] = []
    broken = True

    def sink(batch: Batch) -> None:
        offered.append(batch)
        if broken:
            raise OSError("disk full")
        taken.append(batch)

    b = Batcher(KEY, "h1", sink)
    b.append(b"a")
    for now in (1, 2):
        with pytest.raises(OSError, match="disk full"):
            b.flush(now)
    b.append(b"b")
    broken = False
    b.flush(3)
    assert offered[0] is offered[1] is offered[2] is taken[0]
    assert [x.records for x in taken] == [(b"a",), (b"b",)]
    assert verify_chain([x.head for x in taken], KEY.public) is None


def test_nothing_is_lost_while_another_thread_signs() -> None:
    got: list[Batch] = []
    b = Batcher(KEY, "h1", got.append)
    done = threading.Event()

    def signer() -> None:
        while not done.is_set():
            b.flush(0)

    pace = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        threads = [threading.Thread(target=signer) for _ in range(2)]
        for t in threads:
            t.start()
        positions = [b.append(str(n).encode()) for n in range(20_000)]
    finally:
        sys.setswitchinterval(pace)
        done.set()
    for t in threads:
        t.join()
    b.flush(0)
    assert positions == list(range(20_000))
    assert [r for x in got for r in x.records] == [str(n).encode() for n in positions]
    assert verify_chain([x.head for x in got], KEY.public) is None


def written(path: Path, *groups: list[bytes]) -> list[Batch]:
    sink, out = FileSink(path), []
    b = Batcher(KEY, "h1", sink)
    for group in groups:
        for record in group:
            b.append(record)
        batch = b.flush(1)
        assert batch is not None
        out.append(batch)
    sink.close()
    return out


def test_a_file_gives_back_what_was_written(tmp_path: Path) -> None:
    path = tmp_path / "log"
    wrote = written(path, [b'{"id":"a"}', "naïve €".encode()], [bytes(range(256)), b""])
    assert read_batches(path) == tuple(wrote)
    assert rb"{\"id\":\"a\"}" in path.read_bytes()
    assert path.stat().st_mode & 0o077 == 0


def test_a_torn_last_line_is_dropped_then_cut(tmp_path: Path) -> None:
    path = tmp_path / "log"
    first, second = written(path, [b"a"], [b"b"])
    whole = path.read_bytes()
    start = whole.index(b"\n") + 1
    for cut in (start + 1, len(whole) - 1):
        path.write_bytes(whole[:cut])
        assert read_batches(path) == (first,)
        sink = FileSink(path)
        sink(second)
        sink.close()
        assert path.read_bytes() == whole


def test_a_write_that_failed_half_way_leaves_no_trace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "log"
    sink = FileSink(path)
    b = Batcher(KEY, "h1", sink)
    b.append(b"a")

    def fail(fd: int) -> None:
        raise OSError("disk error")

    with monkeypatch.context() as m:
        m.setattr("scruple.pay.log._sync", fail)
        with pytest.raises(OSError, match="disk error"):
            b.flush(1)
    b.append(b"b")
    b.flush(2)
    sink.close()
    assert [x.records for x in read_batches(path)] == [(b"a",), (b"b",)]


@pytest.mark.parametrize(
    ("old", "new"), [(b'"records"', b'"recorded"'), (b"{", b"["), (b'["a"]', b'["x"]'),
                     (b'["a"]', b"[7]"), (b'"size":1', b'"size":2')],
)  # fmt: skip
def test_damage_before_the_end_is_an_error(tmp_path: Path, old: bytes, new: bytes) -> None:
    path = tmp_path / "log"
    written(path, [b"a"], [b"b"])
    path.write_bytes(path.read_bytes().replace(old, new, 1))
    with pytest.raises(ValueError, match="line 1"):
        read_batches(path)


def test_a_second_writer_is_refused_and_nothing_is_lost(tmp_path: Path) -> None:
    path = tmp_path / "log"
    sink = FileSink(path)
    b = Batcher(KEY, "h1", sink)
    b.append(b"a")
    assert b.waiting == 1
    b.flush(1)
    assert b.waiting == 0
    with pytest.raises(PayError) as e:
        FileSink(path)
    assert e.value.code == "log_open"
    b.append(b"b")
    b.flush(2)
    sink.close()
    FileSink(path).close()
    assert [x.records for x in read_batches(path)] == [(b"a",), (b"b",)]


def test_a_file_that_is_not_a_log_is_left_alone(tmp_path: Path) -> None:
    path = tmp_path / "notes.txt"
    path.write_text("important, and no new line at the end")
    for _ in range(2):
        with pytest.raises(PayError) as e:
            FileSink(path)
        assert e.value.code == "not_a_log"
    assert path.read_text().startswith("important")
