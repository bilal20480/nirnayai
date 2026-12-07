"""Encrypted, content-addressed blob storage (envelope encryption).

File layout under ``root/ab/cd/<sha256>``  (two-level fan-out keeps directories small):

    b"NBL1" | wrap_nonce(12) | wrapped_dek(32+16) | data_nonce(12) | ciphertext+tag

* Each blob gets its own random 256-bit data key (DEK); the DEK is encrypted ("wrapped")
  with the master key. Rotating the master key only re-wraps 48-byte headers.
* The SHA-256 of the *plaintext* is the address, bound into both encryptions as associated
  data, so a blob cannot be swapped for another one without detection.
* Writing the same content twice is a no-op (dedupe); writes go to a temp file and are
  renamed into place atomically, so a crash never leaves a half-written blob.

Production swaps this class for an S3 (ap-south-1) implementation with the same interface.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b"NBL1"


class BlobNotFound(KeyError):
    pass


class BlobStore:
    def __init__(self, root: str | Path, master_key: bytes) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._master = AESGCM(master_key)

    def _path(self, sha: str) -> Path:
        if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
            raise ValueError("invalid blob address")
        return self.root / sha[:2] / sha[2:4] / sha

    def exists(self, sha: str) -> bool:
        return self._path(sha).exists()

    def put(self, data: bytes) -> str:
        sha = hashlib.sha256(data).hexdigest()
        path = self._path(sha)
        if path.exists():
            return sha
        dek = AESGCM.generate_key(bit_length=256)
        wrap_nonce, data_nonce = os.urandom(12), os.urandom(12)
        ad = sha.encode()
        wrapped = self._master.encrypt(wrap_nonce, dek, ad)
        body = AESGCM(dek).encrypt(data_nonce, data, ad)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".tmp{os.getpid()}")
        tmp.write_bytes(MAGIC + wrap_nonce + wrapped + data_nonce + body)
        os.replace(tmp, path)
        return sha

    def get(self, sha: str) -> bytes:
        path = self._path(sha)
        try:
            raw = path.read_bytes()
        except FileNotFoundError as exc:
            raise BlobNotFound(sha) from exc
        if raw[:4] != MAGIC:
            raise ValueError("not a NIRNAY blob")
        wrap_nonce, wrapped, data_nonce, body = raw[4:16], raw[16:64], raw[64:76], raw[76:]
        ad = sha.encode()
        dek = self._master.decrypt(wrap_nonce, wrapped, ad)
        data = AESGCM(dek).decrypt(data_nonce, body, ad)
        if hashlib.sha256(data).hexdigest() != sha:  # pragma: no cover - AEAD already guarantees this
            raise ValueError("blob integrity check failed")
        return data

    def delete(self, sha: str) -> None:
        try:
            self._path(sha).unlink()
        except FileNotFoundError:
            pass
