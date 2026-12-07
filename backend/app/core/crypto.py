"""Field-level encryption, blind indexes and masking for sensitive identifiers.

* ``encrypt``/``decrypt``: AES-256-GCM (authenticated) with a random 96-bit nonce per value.
  Stored form: base64(nonce || ciphertext+tag). O(len) time, +28 bytes overhead.
* ``blind_index``: HMAC-SHA256 of the normalised value. Lets us do equality search and
  uniqueness checks on encrypted data with an ordinary B-tree index (O(log n)) instead of
  decrypting every row (O(n)). Without the key the hash reveals nothing.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_NONCE_BYTES = 12


class Cipher:
    def __init__(self, key: bytes, *, associated_data: bytes = b"nirnay:v1") -> None:
        if len(key) != 32:
            raise ValueError("AES-256 key must be 32 bytes")
        self._aead = AESGCM(key)
        self._ad = associated_data

    def encrypt(self, plaintext: str) -> str:
        nonce = os.urandom(_NONCE_BYTES)
        ct = self._aead.encrypt(nonce, plaintext.encode("utf-8"), self._ad)
        return base64.urlsafe_b64encode(nonce + ct).decode("ascii")

    def decrypt(self, token: str) -> str:
        raw = base64.urlsafe_b64decode(token.encode("ascii"))
        nonce, ct = raw[:_NONCE_BYTES], raw[_NONCE_BYTES:]
        return self._aead.decrypt(nonce, ct, self._ad).decode("utf-8")


class BlindIndexer:
    def __init__(self, key: bytes) -> None:
        self._key = key

    def index(self, value: str, *, purpose: str) -> str:
        # The purpose label stops the same value producing equal hashes across fields.
        msg = f"{purpose}\x1f{value}".encode("utf-8")
        return hmac.new(self._key, msg, hashlib.sha256).hexdigest()


# ---- masking (applied to every API response and log line) -------------------------------

def mask_pan(pan: str | None) -> str | None:
    if not pan:
        return pan
    return f"{pan[:5]}****{pan[-1]}"


def mask_aadhaar_last4(last4: str | None) -> str | None:
    return f"XXXX XXXX {last4}" if last4 else None


def mask_mobile(mobile: str | None) -> str | None:
    if not mobile:
        return mobile
    return f"{mobile[:2]}XXXXXX{mobile[-2:]}"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()
