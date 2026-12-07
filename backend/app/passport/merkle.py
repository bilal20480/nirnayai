"""Canonical JSON, RFC 6962/9162 Merkle tree, inclusion proofs, hash chain (docs/12 §2). Pure."""

from __future__ import annotations

import hashlib
import json
from typing import Any

ZERO = b"\x00" * 32


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode("utf-8")


def leaf_hash(obj: Any) -> bytes:
    return hashlib.sha256(b"\x00" + canonical(obj)).digest()


def node_hash(left: bytes, right: bytes) -> bytes:
    return hashlib.sha256(b"\x01" + left + right).digest()


def _split(n: int) -> int:
    """Largest power of two strictly less than n (n >= 2)."""
    k = 1
    while k << 1 < n:
        k <<= 1
    return k


def root(leaves: list[bytes]) -> bytes:
    """MTH over leaf hashes. O(n)."""
    if not leaves:
        return hashlib.sha256(b"").digest()
    if len(leaves) == 1:
        return leaves[0]
    k = _split(len(leaves))
    return node_hash(root(leaves[:k]), root(leaves[k:]))


def proof(leaves: list[bytes], m: int) -> list[bytes]:
    """RFC 6962 audit path for leaf m: O(log n) hashes."""
    n = len(leaves)
    if not 0 <= m < n:
        raise IndexError("leaf index out of range")
    if n == 1:
        return []
    k = _split(n)
    if m < k:
        return proof(leaves[:k], m) + [root(leaves[k:])]
    return proof(leaves[k:], m - k) + [root(leaves[:k])]


def verify(leaf: bytes, m: int, n: int, path: list[bytes], expected_root: bytes) -> bool:
    """RFC 9162 §2.1.3.2 inclusion-proof verification. O(log n)."""
    if not 0 <= m < n:
        return False
    fn, sn, r = m, n - 1, leaf
    for p in path:
        if sn == 0:
            return False
        if fn & 1 or fn == sn:
            r = node_hash(p, r)
            if not fn & 1:
                while True:
                    fn >>= 1
                    sn >>= 1
                    if fn & 1 or fn == 0:
                        break
        else:
            r = node_hash(r, p)
        fn >>= 1
        sn >>= 1
    return sn == 0 and r == expected_root


def chain(prev: bytes, root_: bytes, seq: int) -> bytes:
    return hashlib.sha256(prev + root_ + seq.to_bytes(8, "big")).digest()
